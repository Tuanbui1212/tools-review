from app.clients.data_client import get_data_client
from app.services.health_service import HealthService


def get_health_service() -> HealthService:
    return HealthService(get_data_client())
