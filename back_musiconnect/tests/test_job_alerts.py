"""
Alerta por e-mail quando uma rotina do agendador falha
(app/services/job_alerts.py e send_job_failure_email).
"""

import asyncio
import logging
from datetime import datetime

import pytest

import app.services.email_service as email_service
import app.services.etl_task as etl_task
import app.services.job_alerts as job_alerts
from app.services.job_alerts import alert_on_failure

log = logging.getLogger("teste.rotina")


@pytest.fixture
def sent(monkeypatch):
    """Captura os alertas em vez de enviá-los; ALERT_EMAIL configurado."""
    calls = []

    async def fake_send(**kwargs):
        calls.append(kwargs)
        return True

    monkeypatch.setattr(job_alerts, "send_job_failure_email", fake_send)
    monkeypatch.setattr(job_alerts.settings, "alert_email", "dev@exemplo.com")
    return calls


def test_rotina_sem_erros_nao_envia_alerta(sent):
    @alert_on_failure("Rotina")
    async def ok():
        log.info("tudo certo")
        log.warning("aviso não conta")
        return 42

    assert asyncio.run(ok()) == 42
    assert sent == []


def test_erros_registrados_geram_um_unico_alerta(sent):
    @alert_on_failure("Coleta")
    async def com_erros():
        log.error("Erro no Musical Chairs: timeout")
        try:
            raise ValueError("resposta inválida")
        except ValueError:
            log.exception("Erro no Gemini")
        return "terminou"

    assert asyncio.run(com_erros()) == "terminou"
    assert len(sent) == 1
    alert = sent[0]
    assert alert["to_email"] == "dev@exemplo.com"
    assert alert["job_name"] == "Coleta"
    messages = [e["message"] for e in alert["errors"]]
    assert messages == ["Erro no Musical Chairs: timeout", "Erro no Gemini"]
    assert alert["errors"][0]["source"] == "teste.rotina"
    assert alert["errors"][1]["where"].startswith("test_job_alerts.py:")


def test_erros_de_subtarefas_entram_no_alerta(sent):
    async def etapa():
        log.error("falha numa subtarefa")

    @alert_on_failure("ETL")
    async def rotina():
        await asyncio.gather(etapa(), etapa())

    asyncio.run(rotina())
    assert len(sent[0]["errors"]) == 2


def test_excecao_nao_tratada_gera_alerta_e_continua_levantando(sent):
    @alert_on_failure("Notificações")
    async def quebra():
        raise RuntimeError("banco fora do ar")

    with pytest.raises(RuntimeError, match="banco fora do ar"):
        asyncio.run(quebra())
    assert len(sent) == 1
    assert "interrompida" in sent[0]["errors"][0]["message"]


def test_erros_fora_de_uma_rotina_nao_sao_coletados(sent):
    @alert_on_failure("Rotina")
    async def ok():
        return None

    async def cenario():
        await ok()
        log.error("erro de uma requisição qualquer, fora da rotina")

    asyncio.run(cenario())
    assert sent == []


def test_sem_alert_email_nao_envia(sent, monkeypatch):
    monkeypatch.setattr(job_alerts.settings, "alert_email", None)

    @alert_on_failure("Rotina")
    async def com_erro():
        log.error("algo falhou")

    asyncio.run(com_erro())
    assert sent == []


def test_falha_no_envio_do_alerta_nao_derruba_a_rotina(monkeypatch):
    async def send_quebrado(**kwargs):
        raise RuntimeError("Resend fora do ar")

    monkeypatch.setattr(job_alerts, "send_job_failure_email", send_quebrado)
    monkeypatch.setattr(job_alerts.settings, "alert_email", "dev@exemplo.com")

    @alert_on_failure("Rotina")
    async def com_erro():
        log.error("algo falhou")
        return "ok"

    assert asyncio.run(com_erro()) == "ok"


def test_etl_com_etapa_falhando_envia_alerta(sent, monkeypatch):
    async def osm_quebrado():
        raise RuntimeError("QLever indisponível")

    monkeypatch.setattr(etl_task, "run_etl", osm_quebrado)
    asyncio.run(etl_task.run_full_etl())
    assert len(sent) == 1
    assert "QLever indisponível" in sent[0]["errors"][0]["message"]
    assert sent[0]["job_name"].startswith("ETL")


def test_email_de_alerta_lista_os_erros_escapados(monkeypatch):
    captured = {}

    async def fake_send_email(**kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(email_service, "_send_email", fake_send_email)
    errors = [{"time": "06:01:02", "source": "scheduler.scrapers",
               "message": "Erro no <WFIMC>", "where": "wfimc_scraper.py:10 (sync)"}]
    errors += [{"time": "06:02:00", "source": "x", "message": f"erro {i}", "where": None}
               for i in range(25)]
    asyncio.run(email_service.send_job_failure_email(
        to_email="dev@exemplo.com", job_name="Coleta",
        started_at=datetime(2026, 12, 8, 6, 0), finished_at=datetime(2026, 12, 8, 6, 20),
        errors=errors))

    assert captured["subject"] == "[MusiConnect] Falha: Coleta"
    html = captured["html"]
    assert "Erro no &lt;WFIMC&gt;" in html
    assert "wfimc_scraper.py:10" in html
    assert "26 erro(s)" in html
    assert "e mais 6 erro(s)" in html
