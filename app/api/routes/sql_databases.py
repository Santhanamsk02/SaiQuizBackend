from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_current_user
from app.models.entities import User
from app.services.sql_databases import get_sql_database_detail, list_sql_database_summaries

router = APIRouter(prefix="/sql", tags=["sql"])


@router.get("/databases")
def list_predefined_sql_databases(_: User = Depends(get_current_user)) -> dict:
    return {"databases": list_sql_database_summaries()}


@router.get("/databases/{db_key}")
def get_predefined_sql_database(db_key: str, _: User = Depends(get_current_user)) -> dict:
    detail = get_sql_database_detail(db_key)
    if not detail:
        raise HTTPException(status_code=404, detail="Predefined SQL database not found")
    return detail
