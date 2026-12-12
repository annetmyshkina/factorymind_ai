from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    model_validator,
)

from app.knowledge.schemas import DocumentType

IncidentStatus = Literal["open", "in_progress", "resolved", "closed"]
IncidentSeverity = Literal["low", "medium", "high", "critical"]


def _reject_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Текстовые поля не должны содержать NUL")
    return value


def _limit_resolution_entries(value: list[str]) -> list[str]:
    if sum(len(item) for item in value) > 8000:
        raise ValueError("Суммарная длина списка не должна превышать 8000 символов")
    return value


AnalysisText = Annotated[
    str,
    Field(min_length=1, max_length=2000),
    AfterValidator(_reject_nul),
]
FeedbackComment = Annotated[
    str,
    Field(min_length=1, max_length=2000),
    AfterValidator(_reject_nul),
]
LegacyActor = Annotated[
    str,
    Field(min_length=1, max_length=200),
    AfterValidator(_reject_nul),
]
ResolutionEntries = Annotated[
    list[AnalysisText],
    Field(min_length=1, max_length=50),
    AfterValidator(_limit_resolution_entries),
]
IncidentAnalysisQuery = Annotated[
    str,
    Field(min_length=2, max_length=500),
    AfterValidator(_reject_nul),
]
CitationId = Annotated[StrictInt, Field(gt=0)]
INCIDENT_DESCRIPTION_MAX_LENGTH = 4000


class IncidentCreate(BaseModel):
    """Данные для создания инцидента."""

    equipment_id: int = Field(
        description="ID оборудования, к которому относится инцидент",
    )
    title: str = Field(
        min_length=1,
        max_length=200,
        description="Краткое описание инцидента",
    )
    description: str | None = Field(
        default=None,
        max_length=INCIDENT_DESCRIPTION_MAX_LENGTH,
        description="Подробное описание (опционально)",
    )
    severity: IncidentSeverity = Field(
        default="medium",
        description="Уровень серьёзности инцидента",
    )
    assigned_to: str | None = Field(
        default=None,
        max_length=100,
        description="Исполнитель (опционально)",
    )


class IncidentUpdate(BaseModel):
    """Обновление инцидента (все поля опциональны)."""

    status: IncidentStatus | None = Field(
        default=None,
        description="Новый статус (переход валидируется системой состояний)",
    )
    assigned_to: str | None = Field(
        default=None,
        max_length=100,
        description="Новый исполнитель",
    )
    severity: IncidentSeverity | None = Field(
        default=None,
        description="Новый уровень серьёзности",
    )
    description: str | None = Field(
        default=None,
        max_length=INCIDENT_DESCRIPTION_MAX_LENGTH,
        description="Новое описание",
    )


class IncidentEventResponse(BaseModel):
    """Событие истории инцидента (аудит)."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="ID события")
    event_type: str = Field(
        description="Тип события: created, status_changed, assigned, deviation_linked",
    )
    payload: dict | None = Field(
        default=None,
        description="Полезная нагрузка события (зависит от типа)",
    )
    created_at: AwareDatetime = Field(description="Время события (UTC)")


class IncidentResponse(BaseModel):
    """Инцидент в ответе API."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="ID инцидента")
    equipment_id: int = Field(description="ID оборудования")
    equipment_code: str = Field(
        description="Код оборудования",
    )
    title: str = Field(description="Краткое описание")
    description: str | None = Field(description="Подробное описание")
    status: IncidentStatus = Field(description="Текущий статус")
    severity: IncidentSeverity = Field(description="Уровень серьёзности")
    assigned_to: str | None = Field(description="Исполнитель")
    created_at: AwareDatetime = Field(description="Создан (UTC)")
    updated_at: AwareDatetime = Field(description="Обновлён (UTC)")
    resolved_at: AwareDatetime | None = Field(
        description="Решён (UTC), null если не решён",
    )


class IncidentDetailResponse(IncidentResponse):
    """Инцидент + связанные отклонения + история событий."""

    deviation_ids: list[int] = Field(
        description="ID отклонений, привязанных к инциденту",
    )
    events: list[IncidentEventResponse] = Field(
        description="История событий инцидента",
    )


class LinkDeviationRequest(BaseModel):
    """Запрос на привязку отклонения к инциденту."""

    deviation_id: int = Field(
        description="ID отклонения (одно отклонение — один инцидент)",
    )


class IncidentAnalysisCreate(BaseModel):
    """Запрос на диагностический анализ инцидента с retrieval."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: IncidentAnalysisQuery
    provider: Literal["ollama", "compatible"]
    model: str | None = Field(default=None, min_length=1, max_length=100)
    max_sources: int = Field(default=5, ge=1, le=10)
    max_experiences: int = Field(default=3, ge=0, le=5)


class IncidentAnalysisCitedItem(BaseModel):
    """Вывод модели с явными ссылками на переданные фрагменты."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: AnalysisText
    source_chunk_ids: list[CitationId] = Field(default_factory=list, max_length=10)
    resolution_ids: list[CitationId] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def source_ids_are_valid(self) -> Self:
        if len(self.source_chunk_ids) != len(set(self.source_chunk_ids)):
            raise ValueError("Ссылки на документы не должны повторяться")
        if len(self.resolution_ids) != len(set(self.resolution_ids)):
            raise ValueError("Ссылки на подтверждённый опыт не должны повторяться")
        if not self.source_chunk_ids and not self.resolution_ids:
            raise ValueError("Вывод должен ссылаться хотя бы на один источник")
        return self


class IncidentAnalysisResult(BaseModel):
    """Проверенная структура диагностической рекомендации."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    observed_facts: list[AnalysisText] = Field(default_factory=list, max_length=30)
    possible_causes: list[IncidentAnalysisCitedItem] = Field(
        default_factory=list,
        max_length=20,
    )
    required_checks: list[IncidentAnalysisCitedItem] = Field(
        default_factory=list,
        max_length=20,
    )
    recommendations: list[IncidentAnalysisCitedItem] = Field(
        default_factory=list,
        max_length=20,
    )
    insufficient_data: list[AnalysisText] = Field(default_factory=list, max_length=20)
    warnings: list[AnalysisText] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def contains_conclusion_or_limitation(self) -> Self:
        has_conclusion = bool(
            self.possible_causes or self.required_checks or self.recommendations
        )
        if not has_conclusion and not self.insufficient_data:
            raise ValueError(
                "Ответ должен содержать выводы или указание на недостаток данных",
            )
        return self


class IncidentAnalysisSourceResponse(BaseModel):
    """Источник, переданный модели и доступный для проверки цитаты."""

    rank: int = Field(gt=0)
    score: float = Field(ge=0)
    chunk_id: int
    chunk_index: int
    content: str
    checksum_sha256: str
    page_start: int | None
    page_end: int | None
    document_id: int
    document_title: str
    document_type: DocumentType
    source_name: str
    document_version_id: int
    document_version: str
    source_uri: str | None
    citation: str


class SimilarIncidentResolution(BaseModel):
    """Активный подтверждённый опыт по похожему инциденту."""

    resolution_id: int
    resolution_revision: int = Field(gt=0)
    incident_id: int
    incident_title: str
    equipment_id: int
    equipment_code: str
    equipment_type: str
    match_scope: Literal["same_equipment", "same_equipment_type"]
    checks_performed: list[str]
    confirmed_cause: str | None
    actions_taken: list[str]
    outcome: str
    confirmed_at: AwareDatetime
    score: float = Field(ge=0)
    citation: str


class IncidentAnalysisExperienceResponse(SimilarIncidentResolution):
    """Снимок подтверждённого опыта, фактически переданный модели."""

    rank: int = Field(gt=0)
    current_revision: int | None = Field(default=None, gt=0)
    current_is_active: bool
    is_stale: bool


class IncidentAnalysisResponse(BaseModel):
    """Сохранённая версия анализа с точным набором источников."""

    id: int
    incident_id: int
    llm_call_id: int | None
    query: str
    prompt_version: str
    status: Literal["completed", "insufficient"]
    result: IncidentAnalysisResult
    sources: list[IncidentAnalysisSourceResponse]
    experiences: list[IncidentAnalysisExperienceResponse]
    has_stale_experience: bool
    created_at: AwareDatetime


FeedbackRating = Literal["helpful", "unhelpful", "incorrect"]


class IncidentAnalysisFeedbackCreate(BaseModel):
    """Субъективная оценка анализа, не являющаяся подтверждением причины."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    rating: FeedbackRating
    comment: FeedbackComment | None = None
    actor: LegacyActor | None = Field(
        default=None,
        description="Устаревшее поле: автор определяется по access-токену",
    )


class IncidentAnalysisFeedbackResponse(BaseModel):
    """Неизменяемая запись обратной связи с атрибуцией автора."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    analysis_id: int
    rating: FeedbackRating
    comment: str | None
    actor: str
    actor_verified: bool
    created_at: AwareDatetime


class IncidentResolutionCreate(BaseModel):
    """Первичное или повторное подтверждение результата диагностики."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    analysis_id: int | None = Field(default=None, gt=0)
    checks_performed: ResolutionEntries
    confirmed_cause: AnalysisText | None = None
    actions_taken: ResolutionEntries
    outcome: AnalysisText
    actor: LegacyActor | None = Field(
        default=None,
        description="Устаревшее поле: автор определяется по access-токену",
    )
    reason: AnalysisText | None = None


class IncidentResolutionUpdate(BaseModel):
    """Исправление текущего результата с обязательным объяснением."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    analysis_id: int | None = Field(default=None, gt=0)
    checks_performed: ResolutionEntries | None = None
    confirmed_cause: AnalysisText | None = None
    actions_taken: ResolutionEntries | None = None
    outcome: AnalysisText | None = None
    actor: LegacyActor | None = Field(
        default=None,
        description="Устаревшее поле: автор определяется по access-токену",
    )
    reason: AnalysisText

    @model_validator(mode="after")
    def contains_resolution_change(self) -> Self:
        change_fields = {
            "analysis_id",
            "checks_performed",
            "confirmed_cause",
            "actions_taken",
            "outcome",
        }
        if not self.model_fields_set.intersection(change_fields):
            raise ValueError("Укажите хотя бы одно изменение результата")
        return self


class IncidentResolutionRevoke(BaseModel):
    """Отзыв ранее подтверждённого результата."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    actor: LegacyActor | None = Field(
        default=None,
        description="Устаревшее поле: автор определяется по access-токену",
    )
    reason: AnalysisText


class IncidentResolutionResponse(BaseModel):
    """Текущий снимок подтверждённого результата диагностики."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    incident_id: int
    analysis_id: int | None
    checks_performed: list[str]
    confirmed_cause: str | None
    actions_taken: list[str]
    outcome: str
    actor: str
    actor_verified: bool
    is_active: bool
    revision: int
    confirmed_at: AwareDatetime
    updated_at: AwareDatetime
    revoked_at: AwareDatetime | None


class IncidentResolutionEventResponse(BaseModel):
    """Запись аудита изменения подтверждённого результата."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    resolution_id: int
    event_type: Literal["confirmed", "corrected", "revoked"]
    actor: str
    actor_verified: bool
    reason: str | None
    before_snapshot: dict[str, object] | None
    after_snapshot: dict[str, object]
    created_at: AwareDatetime
