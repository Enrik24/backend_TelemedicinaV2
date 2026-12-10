"""Worker opt-in de expiración de cupones CU37.

Nunca se inicia en pruebas aisladas: requiere `CRM_COUPON_EXPIRY_WORKER_ENABLED`.
La lectura del cupón ya evalúa su vencimiento; este proceso sólo materializa el
estado `EXPIRADO` y la compensación única.
"""
import logging

from app.core.config import settings
from app.core.database import SessionLocal

from .service import expirar_cupones_vencidos

logger = logging.getLogger(__name__)
scheduler = None


def run_once(session_factory=SessionLocal):
    with session_factory() as db:
        try:
            return expirar_cupones_vencidos(db)
        except Exception:
            db.rollback()
            logger.exception("CU37: falló la expiración de cupones")
            raise


def start():
    global scheduler
    if not settings.CRM_COUPON_EXPIRY_WORKER_ENABLED or scheduler is not None:
        return
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        run_once, "interval", seconds=300, id="crm-coupon-expiry",
        max_instances=1, coalesce=True,
    )
    scheduler.start()


def stop():
    global scheduler
    if scheduler is not None:
        scheduler.shutdown(wait=False)
        scheduler = None
