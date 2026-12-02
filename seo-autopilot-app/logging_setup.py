# -*- coding: utf-8 -*-
"""
logging_setup.py — журнал работы сервера и (по желанию) Sentry.

  LOG_LEVEL=INFO|DEBUG|WARNING — подробность (по умолчанию INFO);
  LOG_FORMAT=json — строки JSON (для Loki/ELK), иначе читаемый текст;
  SENTRY_DSN=https://…  — ошибки уходят в Sentry (нужен пакет sentry-sdk:
  pip install sentry-sdk; без него DSN игнорируется с предупреждением).
"""

import json
import logging
import sys
import time

import config


class _JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        d = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(r.created)),
             "level": r.levelname, "logger": r.name, "msg": r.getMessage()}
        if r.exc_info:
            d["exc"] = self.formatException(r.exc_info)
        for k in ("method", "path", "status", "ms", "ip", "user"):
            if hasattr(r, k):
                d[k] = getattr(r, k)
        return json.dumps(d, ensure_ascii=False)


def setup() -> None:
    root = logging.getLogger("seoap")
    if getattr(root, "_seoap_ready", False):
        return
    h = logging.StreamHandler(sys.stderr)
    h.setFormatter(_JsonFormatter() if config.env("LOG_FORMAT").lower() == "json"
                   else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(h)
    root.setLevel(config.env("LOG_LEVEL", "INFO").upper())
    root.propagate = False
    root._seoap_ready = True
    dsn = config.env("SENTRY_DSN")
    if dsn:
        try:
            import sentry_sdk
            sentry_sdk.init(dsn=dsn, traces_sample_rate=0.0, send_default_pii=False,
                            environment=config.env("SENTRY_ENV", "production"))
            root.info("Sentry подключён")
        except ImportError:
            root.warning("SENTRY_DSN задан, но пакет sentry-sdk не установлен (pip install sentry-sdk)")
