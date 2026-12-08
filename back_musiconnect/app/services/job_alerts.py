"""
Aviso por e-mail quando uma rotina do agendador falha.

Cada rotina (ETL, coleta de oportunidades, notificações) é decorada com
@alert_on_failure. Enquanto ela roda, todo registro de log com nível
ERROR — da própria rotina ou de qualquer função que ela chame (scrapers,
Gemini, Nominatim, banco...) — entra numa lista. No fim, se a lista não
estiver vazia, sai UM e-mail para ALERT_EMAIL com todos os erros.

Só ERROR conta: avisos (WARNING) — como um site fora do ar por algumas
horas ou a cota diária do Gemini esgotada — já têm tratamento próprio e
não geram e-mail. Sem ALERT_EMAIL configurado (computador, testes), nada
é enviado.

A lista fica numa ContextVar, então só entram os erros da tarefa da
rotina (e das subtarefas que ela cria): um erro numa requisição de
usuário que aconteça ao mesmo tempo não é misturado ao alerta.
"""

import functools
import logging
import traceback
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.config import settings
from app.services.email_service import send_job_failure_email

logger = logging.getLogger("services.job_alerts")

_TZ = ZoneInfo("America/Sao_Paulo")
_MAX_MESSAGE_CHARS = 500

_current_errors: ContextVar[list[dict] | None] = ContextVar("job_alert_errors", default=None)


class _ErrorCollector(logging.Handler):
    """Guarda os registros ERROR na lista da rotina em andamento (se houver)."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)

    def emit(self, record: logging.LogRecord) -> None:
        errors = _current_errors.get()
        if errors is None:
            return
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        where = None
        if record.exc_info and record.exc_info[2] is not None:
            frame = traceback.extract_tb(record.exc_info[2])[-1]
            where = f"{Path(frame.filename).name}:{frame.lineno} ({frame.name})"
        errors.append({
            "time": datetime.fromtimestamp(record.created, _TZ).strftime("%H:%M:%S"),
            "source": record.name,
            "message": message[:_MAX_MESSAGE_CHARS],
            "where": where,
        })


_collector = _ErrorCollector()


def _install_collector() -> None:
    root = logging.getLogger()
    if _collector not in root.handlers:
        root.addHandler(_collector)


def alert_on_failure(job_name: str):
    """Decora uma rotina assíncrona do agendador: se ela registrar algum
    erro (ou levantar uma exceção), envia um e-mail de alerta ao final.
    O comportamento da rotina não muda — a exceção, se houver, continua
    sendo levantada depois do aviso."""

    def decorator(func):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            _install_collector()
            errors: list[dict] = []
            token = _current_errors.set(errors)
            started_at = datetime.now(_TZ)
            failure: Exception | None = None
            result = None
            try:
                result = await func(*args, **kwargs)
            except Exception as exc:
                logger.exception(f"[Alerta] {job_name} interrompida por erro não tratado")
                failure = exc
            finally:
                _current_errors.reset(token)

            if errors:
                await _send_alert(job_name, started_at, errors)
            if failure is not None:
                raise failure
            return result

        return wrapper

    return decorator


async def _send_alert(job_name: str, started_at: datetime, errors: list[dict]) -> None:
    if not settings.alert_email:
        logger.warning(
            f"[Alerta] {job_name}: {len(errors)} erro(s), mas ALERT_EMAIL não está "
            "configurado — e-mail de alerta não enviado"
        )
        return
    try:
        await send_job_failure_email(
            to_email=settings.alert_email,
            job_name=job_name,
            started_at=started_at,
            finished_at=datetime.now(_TZ),
            errors=errors,
        )
    except Exception as exc:  # o aviso nunca pode derrubar a rotina
        logger.warning(f"[Alerta] Não foi possível enviar o e-mail de alerta: {exc}")
