"""Characters and world entries, scoped to an adventure."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..models import Adventure, Character, WorldEntry
from ..schemas import CharacterIn, CharacterOut, WorldEntryIn, WorldEntryOut

router = APIRouter()


async def _adv(session: AsyncSession, adventure_id: str) -> Adventure:
    adv = await session.get(Adventure, adventure_id)
    if not adv:
        raise HTTPException(404, "Adventure not found")
    return adv


def _crud(model, schema_in, schema_out, path: str):
    @router.get(f"/adventures/{{adventure_id}}/{path}", response_model=list[schema_out], name=f"list_{path}")
    async def list_items(adventure_id: str, session: AsyncSession = Depends(get_session)):
        await _adv(session, adventure_id)
        rows = await session.execute(
            select(model).where(model.adventure_id == adventure_id).order_by(model.created_at)
        )
        return rows.scalars().all()

    @router.post(f"/adventures/{{adventure_id}}/{path}", response_model=schema_out, name=f"create_{path}")
    async def create_item(adventure_id: str, body: schema_in, session: AsyncSession = Depends(get_session)):
        await _adv(session, adventure_id)
        item = model(adventure_id=adventure_id, **body.model_dump())
        session.add(item)
        await session.commit()
        await session.refresh(item)
        return item

    @router.put(f"/adventures/{{adventure_id}}/{path}/{{item_id}}", response_model=schema_out, name=f"update_{path}")
    async def update_item(adventure_id: str, item_id: str, body: schema_in, session: AsyncSession = Depends(get_session)):
        item = await session.get(model, item_id)
        if not item or item.adventure_id != adventure_id:
            raise HTTPException(404, "Not found")
        for k, v in body.model_dump().items():
            setattr(item, k, v)
        await session.commit()
        await session.refresh(item)
        return item

    @router.delete(f"/adventures/{{adventure_id}}/{path}/{{item_id}}", name=f"delete_{path}")
    async def delete_item(adventure_id: str, item_id: str, session: AsyncSession = Depends(get_session)):
        item = await session.get(model, item_id)
        if not item or item.adventure_id != adventure_id:
            raise HTTPException(404, "Not found")
        await session.delete(item)
        await session.commit()
        return {"ok": True}


_crud(Character, CharacterIn, CharacterOut, "characters")
_crud(WorldEntry, WorldEntryIn, WorldEntryOut, "world")
