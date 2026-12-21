"""Проверки перед выгрузкой (Коммит 17): штрихкоды GS1 + чеклист
сертификатов по ТН ВЭД.

Маршруты:
  GET  /api/preexport/checks?ids=&platform=  — полный прогон проверок по
        товарам пользователя: issues + чеклист требуемых документов;
  GET  /api/preexport/cert-rules?tnved=      — справочная запись по коду
        ТН ВЭД (снапшот static/cert_rules.json, кэш 24 ч);
  PATCH /api/products/{id}/certs             — upsert статусов документов
        (в routers/products/_single.py, рядом с остальными правками товара).

Проверки справочные, бесплатны и НЕ блокируют выгрузку (дисклеймер —
в ответе checks и в UI): меньше отказов модерации → доверие и конверсия.
Требуемые документы не выдумываются: только снапшот с датой и
источниками (ПП РФ 2425, решения ЕЭК/КТС, ТР ТС 007/008/009/017/019/025,
004+020). Непокрытые коды → CERT_UNKNOWN.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.auth import get_current_user
from core.rate_limit import limiter
from database.models import Product, ProductCertDoc, User
from database.session import get_async_db
from services import preexport_checks
from services.funnel import emit

router = APIRouter(prefix="/api/preexport", tags=["Preexport"])

# Один прогон проверок тянет товары + статусы документов: батч-лимит как у
# tnved/batch-suggest (защита от «проверить весь каталог в одном запросе»)
CHECKS_BATCH_LIMIT = 500


def _cert_docs_payload(rows: list[ProductCertDoc]) -> dict[int, dict]:
    """Строки product_cert_docs → {product_id: {doc_type: {...}}}."""
    payload: dict[int, dict] = {}
    for row in rows:
        payload.setdefault(row.product_id, {})[row.doc_type] = {
            "status": row.status,
            "number": row.number,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        }
    return payload


@limiter.limit("30/minute")
@router.get("/checks")
async def run_checks(
    request: Request,
    platform: str = Query(..., min_length=2, max_length=20, description="Целевая площадка"),
    # R58 (бэклог аудита R56 §7): max_length синхронизирован с лимитом партии —
    # 13 символов на id (12 цифр + запятая) покрывает любые serial-int;
    # батч из 500 id обязан проходить по длине (раньше длинные id резались
    # на 422 раньше, чем срабатывал человекочитаемый лимит 400 ниже)
    ids: str = Query(
        ...,
        min_length=1,
        max_length=CHECKS_BATCH_LIMIT * 13,
        description="ID товаров через запятую",
    ),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Прогон проверок перед выгрузкой: issues + чеклист сертификатов.

    Только свои товары (IDOR): чужие ID молча исключаются из выборки —
    их существование не раскрывается.
    """
    try:
        product_ids = [int(x) for x in ids.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(status_code=400, detail="ids — числа через запятую") from None
    if not product_ids:
        raise HTTPException(status_code=400, detail="Не указаны товары")
    if len(product_ids) > CHECKS_BATCH_LIMIT:
        raise HTTPException(
            status_code=400, detail=f"Не более {CHECKS_BATCH_LIMIT} товаров за один запрос"
        )

    products = (
        (
            await db.execute(
                select(Product).where(
                    Product.id.in_(product_ids), Product.user_id == current_user.id
                )
            )
        )
        .scalars()
        .all()
    )
    if not products:
        raise HTTPException(status_code=404, detail="Товары не найдены")

    product_dicts = [
        {
            "id": p.id,
            "name": p.name,
            "category": p.category,
            "barcode": p.barcode,
            "okpd_code": p.okpd_code,
        }
        for p in products
    ]

    cert_rows = (
        (
            await db.execute(
                select(ProductCertDoc).where(
                    ProductCertDoc.product_id.in_([p.id for p in products])
                )
            )
        )
        .scalars()
        .all()
    )
    result = preexport_checks.run(product_dicts, platform, cert_docs=_cert_docs_payload(cert_rows))

    issues_flat = [i for rows in result["issues_by_product"].values() for i in rows]
    emit(
        "preexport_check_run",
        user=current_user,
        request=request,
        props={
            "platform": platform,
            "products": len(products),
            "issues": len(issues_flat),
            "checklist_rows": sum(1 for c in result["checklist"] if c["required"]),
        },
    )

    return {
        "success": True,
        "platform": platform,
        "total": len(products),
        "issues": [
            {"product_id": int(pid), "issues": rows}
            for pid, rows in result["issues_by_product"].items()
        ],
        "checklist": result["checklist"],
        "barcode_strict": result["barcode_strict"],
        "disclaimer": (
            "Чеклист справочный и не является юридической консультацией: "
            "форма подтверждения зависит от назначения и возраста потребителя. "
            "Финальное решение — орган по сертификации."
        ),
    }


@limiter.limit("60/minute")
@router.get("/cert-rules")
def cert_rules(
    request: Request,
    tnved: str = Query(..., min_length=2, max_length=10, description="Код ТН ВЭД"),
    current_user: User = Depends(get_current_user),
):
    """Справочная запись снапшота по коду ТН ВЭД (кэш 24 ч).

    Непокрытый код → matched=[] и covered=false — честно, без фантазий.
    """
    matched = preexport_checks.match_rules(tnved)
    meta = preexport_checks._load_rules_cached().get("_meta", {})
    return {
        "success": True,
        "tnved": preexport_checks._normalize_code(tnved),
        "covered": bool(matched),
        "matched": [
            {
                "doc_type": r["doc_type"],
                "doc_label": preexport_checks.DOC_TYPE_LABELS.get(r["doc_type"], r["doc_type"]),
                "regulation": r["regulation"],
                "note": r.get("note", ""),
            }
            for r in matched
        ],
        "snapshot_date": meta.get("snapshot_date"),
        "sources": [s.get("name") for s in meta.get("sources", [])][:8],
        "disclaimer": meta.get("disclaimer"),
    }
