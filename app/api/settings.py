from typing import Any, Dict

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth.deps import require_human_auth
from app.db.database import db_helper
from app.shared.settings_store import get_settings_map_async, upsert_settings_map_async

router = APIRouter(prefix="/settings", tags=["Settings"], dependencies=[Depends(require_human_auth)])

DEFAULT_INVENTORY_SETTINGS: Dict[str, Any] = {
    "sku_template": "{PREFIX}-{NAME}-{NUMBERS}",
    "sku_prefix": "SVP",
    "sku_random_digits": 6,
    "low_stock_threshold": 10,
    "reservation_ttl_minutes": 30,
}


class InventorySettingsUpdate(BaseModel):
    sku_template: str | None = None
    sku_prefix: str | None = None
    sku_random_digits: int | None = None
    low_stock_threshold: int | None = None
    reservation_ttl_minutes: int | None = None


@router.get("", response_model=Dict[str, Any])
async def get_inventory_settings():
    async with db_helper.get_db_connection() as db:
        return await get_settings_map_async(db, DEFAULT_INVENTORY_SETTINGS)


@router.put("", response_model=Dict[str, Any])
async def update_inventory_settings(payload: InventorySettingsUpdate):
    async with db_helper.get_db_connection() as db:
        return await upsert_settings_map_async(
            db, payload.model_dump(exclude_none=True), DEFAULT_INVENTORY_SETTINGS
        )

