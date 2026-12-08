"""Фильтры выборки товаров: одинаковая семантика для синхронного (Query)
и асинхронного (Select) контуров — владелец/админ, поиск, статус, источник."""

from database.models import Product
from services.bulk_ops import escape_like


class _FiltersMixin:
    """_apply_filters / _apply_async_filters (Р14)."""

    @staticmethod
    def _apply_filters(query, user_id, is_admin, search, status, source):
        if not is_admin and user_id is not None:
            query = query.filter(Product.user_id == user_id)
        if search:
            # R56: % и _ из ввода экранируются (как в categories_suggest),
            # иначе «%%%» = пустой фильтр + лишняя нагрузка на БД
            query = query.filter(Product.name.ilike(f"%{escape_like(search)}%"))
        if status:
            query = query.filter(Product.status == status)
        if source:
            query = query.filter(Product.source.ilike(f"%{escape_like(source)}%"))
        return query

    @staticmethod
    def _apply_async_filters(stmt, user_id, is_admin, search, status, source):
        if not is_admin and user_id is not None:
            stmt = stmt.where(Product.user_id == user_id)
        if search:
            stmt = stmt.where(Product.name.ilike(f"%{escape_like(search)}%"))
        if status:
            stmt = stmt.where(Product.status == status)
        if source:
            stmt = stmt.where(Product.source.ilike(f"%{escape_like(source)}%"))
        return stmt
