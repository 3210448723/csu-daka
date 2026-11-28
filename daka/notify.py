# -*- coding: utf-8 -*-
"""邮件通知。"""

import smtplib
from email.mime.text import MIMEText
from email.utils import formataddr

from .logger import LOG


def send_mail(cfg, subject, body):
    if not cfg.get("mail_enabled"):
        LOG.info("邮件通知已关闭，跳过发送")
        return False
    from_addr = (cfg.get("mail_from_addr") or "").strip()
    from_pwd = (cfg.get("mail_from_pwd") or "").strip()
    if not from_addr or not from_pwd:
        LOG.warning("未配置发件邮箱（.env 里的 MAIL_FROM_ADDR / MAIL_FROM_PWD），跳过邮件通知")
        return False
    to_addrs = cfg.get("mail_to_addr") or [from_addr]
    msg = MIMEText(body, "plain", "utf-8")
    msg["From"] = formataddr((cfg.get("mail_from_name") or "csu-daka", from_addr))
    msg["To"] = ", ".join(to_addrs)
    msg["Subject"] = subject
    try:
        with smtplib.SMTP_SSL(cfg["mail_smtp_host"], cfg["mail_smtp_port"], timeout=30) as server:
            server.login(from_addr, from_pwd)
            server.sendmail(from_addr, to_addrs, msg.as_string())
        LOG.info("已发送通知邮件：%s", subject)
        return True
    except smtplib.SMTPResponseException as e:
        LOG.warning("邮件发送失败 code=%s msg=%s", e.smtp_code, e.smtp_error)
    except Exception as e:
        LOG.error("邮件发送失败：%s", e)
    return False
