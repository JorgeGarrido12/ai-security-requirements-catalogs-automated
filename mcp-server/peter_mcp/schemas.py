"""Modelo de requisito AI-SEC (10 campos) y conversion a las columnas de Supabase.

El agente trabaja con claves en ingles (formato de la skill). Las tablas de Supabase
usan columnas en espanol. Las listas se guardan como texto JSON para que la ida y
vuelta sea sin perdidas; los registros antiguos en texto plano se leen como lista de
un elemento.
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

CATEGORY_TAGS: dict[str, str] = {
    "Broken Access Control": "BAC",
    "Cryptographic Failures": "CRY",
    "Injection": "INJ",
    "Insecure Design": "ISD",
    "Security Misconfiguration": "SMC",
    "Vulnerable and Outdated Components": "VOC",
    "Identification and Authentication Failures": "IAF",
    "Software and Data Integrity Failures": "SDI",
    "Security Logging and Monitoring Failures": "SLM",
    "Server-Side Request Forgery (SSRF)": "SSR",
}

REQUIREMENT_ID_REGEX = r"^AI-SEC-(BAC|CRY|INJ|ISD|SMC|VOC|IAF|SDI|SLM|SSR)-\d{3}$"
# Igual que la restriccion catalogos_nombre_valido de Supabase.
CATALOG_NAME_REGEX = r"^[A-Za-z0-9][A-Za-z0-9_-]{2,62}$"
# Formato estandar de los catalogos nuevos; 'legado' identifica los anteriores (solo lectura).
STANDARD_FORMAT = "ai-sec-v1"
_ID_PATTERN = re.compile(REQUIREMENT_ID_REGEX)

Category = Literal[
    "Broken Access Control",
    "Cryptographic Failures",
    "Injection",
    "Insecure Design",
    "Security Misconfiguration",
    "Vulnerable and Outdated Components",
    "Identification and Authentication Failures",
    "Software and Data Integrity Failures",
    "Security Logging and Monitoring Failures",
    "Server-Side Request Forgery (SSRF)",
]
Priority = Literal["High", "Medium", "Low"]
VerificationMethod = Literal[
    "SAST",
    "DAST",
    "manual review",
    "penetration testing",
    "configuration review",
    "code review",
    "audit evidence review",
]
RequirementId = Annotated[str, Field(pattern=REQUIREMENT_ID_REGEX)]
NonEmptyText = Annotated[str, Field(min_length=1, max_length=4000)]

# Correspondencia clave del agente -> columna de Supabase.
FIELD_TO_COLUMN: dict[str, str] = {
    "requirement_id": "requerimiento_id",
    "description": "descripcion",
    "normative_references": "referencia_normativa",
    "priority": "prioridad",
    "rationale": "justificacion",
    "verification_methods": "metodo_validacion",
    "dependencies_exclusions": "dependencias_exclusiones",
    "category": "categoria",
    "practical_example": "ejemplo_practico",
    "validation_criteria": "criterios_validacion",
}
COLUMN_TO_FIELD: dict[str, str] = {v: k for k, v in FIELD_TO_COLUMN.items()}
_LIST_FIELDS = ("normative_references", "verification_methods", "validation_criteria")


class Requirement(BaseModel):
    """Requisito con exactamente las 10 claves definidas en la skill."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    requirement_id: RequirementId
    description: NonEmptyText
    normative_references: Annotated[list[NonEmptyText], Field(min_length=1, max_length=20)]
    priority: Priority
    rationale: NonEmptyText
    verification_methods: Annotated[list[VerificationMethod], Field(min_length=1, max_length=7)]
    dependencies_exclusions: Union[Literal["None"], Annotated[list[RequirementId], Field(min_length=1)]]
    category: Category
    practical_example: NonEmptyText
    validation_criteria: Annotated[list[NonEmptyText], Field(min_length=1, max_length=20)]

    @model_validator(mode="after")
    def _tag_matches_category(self) -> "Requirement":
        tag = self.requirement_id.split("-")[2]
        expected = CATEGORY_TAGS[self.category]
        if tag != expected:
            raise ValueError(
                f"{self.requirement_id}: la etiqueta {tag} no corresponde a la categoria "
                f"'{self.category}' (esperada {expected})"
            )
        if isinstance(self.dependencies_exclusions, list) and self.requirement_id in self.dependencies_exclusions:
            raise ValueError(f"{self.requirement_id}: no puede depender de si mismo")
        return self


def requirement_to_row(req: Requirement) -> dict[str, str]:
    """Convierte un requisito validado en una fila con columnas de Supabase."""
    data = req.model_dump()
    row: dict[str, str] = {}
    for field, column in FIELD_TO_COLUMN.items():
        value = data[field]
        if isinstance(value, list):
            row[column] = json.dumps(value, ensure_ascii=False)
        else:
            row[column] = value
    return row


def _parse_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    text = str(value).strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(v) for v in parsed]
        except json.JSONDecodeError:
            pass
    return [text]


def row_to_requirement_dict(row: dict[str, Any]) -> dict[str, Any]:
    """Convierte una fila de Supabase al formato del agente sin validacion estricta.

    Los registros historicos pueden no cumplir el esquema actual; se devuelven tal cual
    para que el agente pueda deduplicar contra ellos.
    """
    out: dict[str, Any] = {}
    for column, field in COLUMN_TO_FIELD.items():
        if column not in row:
            continue
        value = row[column]
        if field in _LIST_FIELDS:
            out[field] = _parse_list(value)
        elif field == "dependencies_exclusions":
            parsed = _parse_list(value)
            out[field] = "None" if not parsed or parsed == ["None"] else parsed
        else:
            out[field] = value
    for column, field in (("version", "version"), ("revision_catalogo", "catalog_revision"), ("fecha_creacion", "created_at"), ("fecha_actualizacion", "updated_at")):
        if column in row:
            out[field] = row[column]
    return out


def next_ids_by_tag(existing_ids: list[str]) -> dict[str, str]:
    """Calcula el siguiente identificador libre por etiqueta (regla NNN de la skill)."""
    highest: dict[str, int] = {tag: 0 for tag in CATEGORY_TAGS.values()}
    for rid in existing_ids:
        if rid and _ID_PATTERN.fullmatch(rid):
            _, _, tag, number = rid.split("-")
            highest[tag] = max(highest[tag], int(number))
    return {tag: f"AI-SEC-{tag}-{n + 1:03d}" for tag, n in highest.items()}


def check_batch(batch: list[Requirement], existing_ids: set[str]) -> list[str]:
    """Comprueba IDs repetidos en el lote y dependencias hacia IDs inexistentes.

    Una dependencia es valida si el ID ya existe en el catalogo o aparece antes en el lote.
    """
    errors: list[str] = []
    seen: set[str] = set()
    for req in batch:
        if req.requirement_id in seen:
            errors.append(f"{req.requirement_id}: identificador repetido en el lote")
        if isinstance(req.dependencies_exclusions, list):
            for dep in req.dependencies_exclusions:
                if dep not in existing_ids and dep not in seen:
                    errors.append(
                        f"{req.requirement_id}: la dependencia {dep} no existe en el catalogo "
                        "ni aparece antes en el lote"
                    )
        seen.add(req.requirement_id)
    return errors
