from app import __version__
from app.clients.data_client import DataClient
from app.clients.redis_client import ping_redis
from app.core.config import get_settings
from app.schemas.health import HealthResponse


class HealthService:
    def __init__(self, data_client: DataClient) -> None:
        self.data_client = data_client

    def check(self) -> HealthResponse:
        services = {
            "broker": ping_redis(),
            # D075: worker tự đọc / ghi DB (không qua Main)
            "database": self.data_client.is_reachable(),
        }
        status = "ok" if all(services.values()) else "degraded"
        return HealthResponse(
            status=status,
            version=__version__,
            worker_name=get_settings().worker_name,
            services=services,
        )
