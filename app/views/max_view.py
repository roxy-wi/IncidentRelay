"""Authenticated profile linking and secret-verified, fast MAX webhook intake."""

import hmac
import json

from flask import Blueprint, jsonify, request
from peewee import DoesNotExist

from app.modules.db import channels_repo, users_repo
from app.modules.db.models import User
from app.notifiers.max.updates import create_link_token, enqueue_update
from app.services.audit import write_audit

max_bp = Blueprint("max_api", __name__)


@max_bp.route("/api/profile/max-link", methods=["POST", "DELETE"])
def max_profile_link():
    user = getattr(request, "current_user", None)
    if not user:
        return jsonify({"error": "authentication_required"}), 401
    if request.method == "DELETE":
        with User._meta.database.atomic():
            users_repo.clear_max_identity(user.id)
            write_audit("profile.max.unlink", object_type="user", object_id=user.id, user_id=user.id)
        return jsonify({"status": "unlinked"})
    response = jsonify({"command": f"/link {create_link_token(user)}", "expires_in": 600})
    response.headers["Cache-Control"] = "no-store"
    return response


@max_bp.route("/api/integrations/max/<int:channel_id>", methods=["POST"])
def max_webhook(channel_id):
    try:
        channel = channels_repo.get_channel(channel_id)
    except DoesNotExist:
        return jsonify({"error": "not_found"}), 404
    config = channel.config or {}
    secret = config.get("webhook_secret") or ""
    supplied = request.headers.get("X-Max-Bot-Api-Secret", "")
    if (channel.channel_type != "max" or not channel.enabled
            or config.get("connection_mode") != "webhook" or not secret
            or not hmac.compare_digest(supplied.encode(), secret.encode())):
        return jsonify({"error": "forbidden"}), 403
    if request.content_length is not None and request.content_length > 65536:
        return jsonify({"error": "payload_too_large"}), 413
    raw = request.stream.read(65537)
    if len(raw) > 65536:
        return jsonify({"error": "payload_too_large"}), 413
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError):
        return jsonify({"error": "invalid_update"}), 400
    if not isinstance(payload, dict):
        return jsonify({"error": "invalid_update"}), 400
    try:
        enqueue_update(channel, payload)
    except ValueError:
        return jsonify({"error": "invalid_update"}), 400
    return jsonify({"status": "ok"})
