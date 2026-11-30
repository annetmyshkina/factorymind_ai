from fastapi import APIRouter

from app.ai.router import router as ai_router
from app.api.health import router as health_router
from app.auth.router import router as auth_router
from app.crm.router import connections_router as crm_connections_router
from app.crm.router import tasks_router as crm_tasks_router
from app.equipment.api_key_router import router as equipment_api_key_router
from app.equipment.router import router as equipment_router
from app.evaluation.router import router as evaluation_router
from app.experiments.router import router as experiments_router
from app.incidents.feedback_router import router as feedback_router
from app.incidents.router import router as incidents_router
from app.knowledge.router import router as knowledge_router
from app.monitoring.router import router as monitoring_router
from app.observability.router import router as observability_router
from app.telemetry.health_router import router as telemetry_health_router
from app.telemetry.router import router as telemetry_router

api_router = APIRouter()

api_router.include_router(health_router)
api_router.include_router(observability_router)
api_router.include_router(auth_router)
api_router.include_router(crm_connections_router)
api_router.include_router(crm_tasks_router)
api_router.include_router(telemetry_health_router)
api_router.include_router(equipment_router)
api_router.include_router(equipment_api_key_router)
api_router.include_router(telemetry_router)
api_router.include_router(monitoring_router)
api_router.include_router(incidents_router)
api_router.include_router(feedback_router)
api_router.include_router(knowledge_router)
api_router.include_router(ai_router)
api_router.include_router(experiments_router)
api_router.include_router(evaluation_router)
