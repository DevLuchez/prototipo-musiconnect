"""
Envio de e-mail transacional via Resend (https://resend.com).

O remetente vem de RESEND_FROM_EMAIL e usa o domínio próprio
musiconnect.app.br, verificado no Resend (registros DKIM/SPF no DNS do
registro.br) — assim o envio funciona para qualquer destinatário. Com o
remetente de teste onboarding@resend.dev, o Resend só entrega para o
e-mail da própria conta.
"""

import html as html_lib
import logging
from datetime import datetime

import httpx

from app.config import settings

logger = logging.getLogger("services.email")

_RESEND_URL = "https://api.resend.com/emails"

# Links https no domínio do app (o Gmail remove links musiconnect://). Com
# o app instalado, o Android abre o app direto (App Links, verificados por
# /.well-known/assetlinks.json); sem o app, abrem as páginas de
# app/routers/web_links.py.


def build_confirmation_link(token: str) -> str:
    return f"{settings.public_base_url}/confirmar?token={token}"


def build_reset_password_link(token: str) -> str:
    return f"{settings.public_base_url}/redefinir-senha?token={token}"


async def _send_email(*, to_email: str, subject: str, html: str) -> bool:
    """Chamada de baixo nível pra API do Resend. Retorna True se aceito
    (não garante entrega, só que a API aceitou o envio)."""

    if not settings.resend_api_key:
        logger.warning(
            "[EmailService] RESEND_API_KEY não configurada — e-mail não enviado "
            "(assunto=%s, destino=%s)",
            subject,
            to_email,
        )
        return False

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                _RESEND_URL,
                headers={
                    "Authorization": f"Bearer {settings.resend_api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "from": f"MusiConnect <{settings.resend_from_email}>",
                    "to": [to_email],
                    "subject": subject,
                    "html": html,
                },
            )
        if response.status_code >= 400:
            logger.error(
                "[EmailService] Resend recusou o envio (status=%s): %s",
                response.status_code,
                response.text,
            )
            return False
        logger.info("[EmailService] E-mail '%s' enviado para %s", subject, to_email)
        return True
    except httpx.HTTPError as e:
        logger.error("[EmailService] Exceção ao enviar e-mail: %s", e)
        return False


def _logo_html() -> str:
    """Logo estendida no topo, servida pela página do site (e-mail não
    aceita imagem embutida em todos os clientes). Se as imagens estiverem
    bloqueadas, o `alt` aparece em rosa no lugar."""
    return f"""
      <p style="text-align:center;margin:0 0 24px;">
        <img src="{settings.public_base_url}/logo-extended.png" alt="MusiConnect"
             width="180" style="display:inline-block;width:180px;height:auto;border:0;
             color:#DF2881;font-size:22px;font-weight:bold;">
      </p>
    """


def _button_html(link: str, label: str) -> str:
    return f"""
      <p>
        <a href="{link}"
           style="display:inline-block;background:#DF2881;color:#fff;
                  padding:12px 24px;border-radius:24px;text-decoration:none;
                  font-weight:bold;">
          {label}
        </a>
      </p>
    """


async def send_confirmation_email(*, to_email: str, token: str) -> bool:
    """Envia o e-mail de confirmação de cadastro."""
    link = build_confirmation_link(token)
    html = f"""
    <div style="font-family: sans-serif; max-width: 480px; margin: 0 auto;">
      {_logo_html()}
      <p>Confirme seu e-mail para concluir seu cadastro no MusiConnect.</p>
      {_button_html(link, "Confirmar e-mail")}
      <p style="color:#888;font-size:12px;">
        Esse link expira em 24 horas. Se você não criou uma conta no MusiConnect, ignore este e-mail.
      </p>
    </div>
    """
    return await _send_email(
        to_email=to_email, subject="Confirme seu e-mail — MusiConnect", html=html
    )


async def send_password_reset_email(*, to_email: str, token: str) -> bool:
    """Envia o e-mail de redefinição de senha (link válido por 15min)."""
    link = build_reset_password_link(token)
    html = f"""
    <div style="font-family: sans-serif; max-width: 480px; margin: 0 auto;">
      {_logo_html()}
      <p>Recebemos um pedido para redefinir a senha da sua conta no MusiConnect.</p>
      {_button_html(link, "Redefinir senha")}
      <p style="color:#888;font-size:12px;">
        Esse link expira em 15 minutos. Se você não pediu essa redefinição,
        ignore este e-mail — sua senha continua a mesma.
      </p>
    </div>
    """
    return await _send_email(
        to_email=to_email, subject="Redefinir sua senha — MusiConnect", html=html
    )


_MAX_ALERT_ERRORS = 20


async def send_job_failure_email(
    *,
    to_email: str,
    job_name: str,
    started_at: datetime,
    finished_at: datetime,
    errors: list[dict],
) -> bool:
    """Alerta para a desenvolvedora: uma rotina do agendador registrou
    erros (ver app/services/job_alerts.py). Lista até 20 erros; o restante
    fica no log do servidor."""
    items = []
    for err in errors[:_MAX_ALERT_ERRORS]:
        where = (
            f'<br><span style="color:#888;font-size:12px;">{html_lib.escape(err["where"])}</span>'
            if err.get("where") else ""
        )
        items.append(
            f'<li style="margin-bottom:10px;">'
            f'<code style="color:#888;">{html_lib.escape(err["time"])} · '
            f'{html_lib.escape(err["source"])}</code><br>'
            f'{html_lib.escape(err["message"])}{where}</li>'
        )
    hidden = len(errors) - _MAX_ALERT_ERRORS
    if hidden > 0:
        items.append(f"<li>… e mais {hidden} erro(s) no log.</li>")

    html = f"""
    <div style="font-family: sans-serif; max-width: 640px; margin: 0 auto;">
      <h2 style="color:#DF2881;margin:0 0 8px;">Falha em: {html_lib.escape(job_name)}</h2>
      <p style="margin:0 0 16px;color:#555;">
        Execução de {started_at:%d/%m/%Y} das {started_at:%H:%M} às {finished_at:%H:%M}
        (horário de Brasília) — {len(errors)} erro(s).
      </p>
      <ul style="padding-left:20px;">{"".join(items)}</ul>
      <p style="color:#888;font-size:12px;">
        Log completo no servidor:<br>
        <code>cd /opt/musiconnect &amp;&amp; docker compose logs api --since 24h | grep -E "ERROR|Erro"</code>
      </p>
    </div>
    """
    return await _send_email(
        to_email=to_email,
        subject=f"[MusiConnect] Falha: {job_name}",
        html=html,
    )
