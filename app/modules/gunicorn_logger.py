from gunicorn.glogging import Logger

from app.modules.redaction import redact_string


class WebhookSafeLogger(Logger):
    """Keep secret webhook URLs out of Gunicorn's access log."""

    def atoms(self, resp, req, environ, request_time):
        atoms = super().atoms(resp, req, environ, request_time)
        for key in ("r", "U", "f"):
            atoms[key] = redact_string(atoms[key])
        return atoms
