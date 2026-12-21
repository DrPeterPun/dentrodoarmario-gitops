#!/usr/bin/env python3
"""Check tracked credentials and send Discord rotation reminders."""

from __future__ import annotations

import base64
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

GITHUB_API = "https://api.github.com/user"
GHCR_TOKEN_URL = "https://ghcr.io/token"
STATE_CONFIGMAP = "credential-watch-state"
HttpFn = Callable[..., tuple[int, dict[str, str], bytes]]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_expiry(value: str | None) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    text = text.replace(" UTC", "+00:00").replace("Z", "+00:00")
    if " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def days_until(expires_at: datetime, now: datetime) -> int:
    return (expires_at.astimezone(timezone.utc).date() - now.astimezone(timezone.utc).date()).days


def format_expiry(expires_at: datetime) -> str:
    return expires_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def notify_reason(
    *,
    invalid: bool,
    expires_at: datetime | None,
    now: datetime,
    sent: dict[str, str],
) -> str | None:
    today = now.astimezone(timezone.utc).date().isoformat()
    if invalid:
        return None if sent.get("invalid") == today else "invalid"
    if expires_at is None:
        return None
    if now >= expires_at:
        return None if sent.get("expired") == today else "expired"
    remaining = days_until(expires_at, now)
    if remaining <= 0:
        return None if sent.get("expires-today") == today else "expires-today"
    if remaining in {5, 4, 3, 2, 1}:
        key = f"warn-{remaining}"
        return None if sent.get(key) == today else key
    if 6 <= remaining <= 10 and "warn-10" not in sent:
        return "warn-10"
    return None


def mark_sent(sent: dict[str, str], reason: str, now: datetime) -> dict[str, str]:
    updated = dict(sent)
    today = now.astimezone(timezone.utc).date().isoformat()
    updated[reason] = today
    if reason == "warn-10":
        updated["warn-10"] = today
    return updated


def build_message(
    credential: dict[str, Any],
    *,
    reason: str,
    expires_at: datetime | None,
    now: datetime | None = None,
) -> str:
    name = credential["name"]
    location = f"{credential['secret_namespace']}/{credential['secret_name']}"
    rotation = (credential.get("rotation") or "").strip()
    now = now or utcnow()
    if reason == "invalid":
        status = f"Credential {name} ({location}) is invalid or was rejected by GitHub."
    elif reason == "expired":
        when = format_expiry(expires_at) if expires_at else "unknown time"
        status = f"Credential {name} ({location}) expired at {when}."
    elif reason == "expires-today":
        when = format_expiry(expires_at) if expires_at else "today"
        status = f"Credential {name} ({location}) expires today ({when}). 0 days remain."
    elif reason.startswith("warn-"):
        remaining = days_until(expires_at, now) if expires_at is not None else int(reason.split("-", 1)[1])
        when = format_expiry(expires_at) if expires_at else "the configured date"
        day_word = "day" if remaining == 1 else "days"
        status = (
            f"Credential {name} ({location}) expires in {remaining} {day_word} ({when})."
        )
    else:
        status = f"Credential {name} ({location}) needs rotation."
    if rotation:
        return f"{status}\n{rotation}"
    return status


def load_credentials(path: str) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    credentials = payload.get("credentials") or []
    if not isinstance(credentials, list) or not credentials:
        raise RuntimeError("credentials.json has no credentials to track.")
    return credentials


def redact(text: str, secrets: list[str]) -> str:
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "[redacted]")
    return redacted


def http_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: int = 30,
    context: ssl.SSLContext | None = None,
) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


class ClusterClient:
    def __init__(self, http: HttpFn = http_request) -> None:
        token_path = "/var/run/secrets/kubernetes.io/serviceaccount/token"
        ca_path = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
        namespace_path = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"
        with open(token_path, encoding="utf-8") as handle:
            self.token = handle.read().strip()
        with open(namespace_path, encoding="utf-8") as handle:
            self.namespace = handle.read().strip()
        self.context = ssl.create_default_context(cafile=ca_path)
        self.http = http
        self.base = "https://kubernetes.default.svc"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }

    def get_secret(self, namespace: str, name: str) -> dict[str, Any]:
        status, _, body = self.http(
            f"{self.base}/api/v1/namespaces/{namespace}/secrets/{name}",
            headers=self._headers(),
            context=self.context,
        )
        if status != 200:
            raise RuntimeError(f"Could not read secret {namespace}/{name} (HTTP {status}).")
        return json.loads(body.decode())

    def load_state(self) -> dict[str, Any]:
        status, _, body = self.http(
            f"{self.base}/api/v1/namespaces/{self.namespace}/configmaps/{STATE_CONFIGMAP}",
            headers=self._headers(),
            context=self.context,
        )
        if status == 404:
            return {"credentials": {}}
        if status != 200:
            raise RuntimeError(f"Could not read notification state (HTTP {status}).")
        data = json.loads(body.decode()).get("data") or {}
        raw = data.get("state.json") or "{}"
        parsed = json.loads(raw)
        parsed.setdefault("credentials", {})
        return parsed

    def save_state(self, state: dict[str, Any]) -> None:
        payload = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": STATE_CONFIGMAP, "namespace": self.namespace},
            "data": {"state.json": json.dumps(state, sort_keys=True)},
        }
        headers = self._headers() | {"Content-Type": "application/json"}
        status, _, body = self.http(
            f"{self.base}/api/v1/namespaces/{self.namespace}/configmaps/{STATE_CONFIGMAP}",
            headers=self._headers(),
            context=self.context,
        )
        if status == 404:
            status, _, body = self.http(
                f"{self.base}/api/v1/namespaces/{self.namespace}/configmaps",
                method="POST",
                headers=headers,
                body=json.dumps(payload).encode(),
                context=self.context,
            )
        else:
            current = json.loads(body.decode() or "{}")
            resource_version = ((current.get("metadata") or {}).get("resourceVersion"))
            if resource_version:
                payload["metadata"]["resourceVersion"] = resource_version
            status, _, body = self.http(
                f"{self.base}/api/v1/namespaces/{self.namespace}/configmaps/{STATE_CONFIGMAP}",
                method="PUT",
                headers=headers,
                body=json.dumps(payload).encode(),
                context=self.context,
            )
        if status not in {200, 201}:
            raise RuntimeError(f"Could not save notification state (HTTP {status}).")


def decode_secret_value(secret: dict[str, Any], credential: dict[str, Any]) -> tuple[str, str]:
    data = secret.get("data") or {}
    secret_type = credential.get("secret_type") or secret.get("type") or ""
    if secret_type in {"kubernetes.io/dockerconfigjson", "dockerconfigjson"}:
        raw = base64.b64decode(data[".dockerconfigjson"])
        config = json.loads(raw.decode())
        registry = credential.get("registry") or "ghcr.io"
        auth = (config.get("auths") or {}).get(registry) or {}
        username = auth.get("username") or ""
        password = auth.get("password") or ""
        if not password and auth.get("auth"):
            decoded = base64.b64decode(auth["auth"]).decode()
            username, _, password = decoded.partition(":")
        if not password:
            raise RuntimeError("Docker registry secret is missing a password.")
        return username, password
    key = credential.get("secret_key") or "token"
    if key not in data:
        raise RuntimeError(f"Secret is missing key {key}.")
    return credential.get("username") or "", base64.b64decode(data[key]).decode()


def check_github_pat(
    token: str,
    credential: dict[str, Any],
    http: HttpFn = http_request,
) -> tuple[bool, datetime | None, str]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "credential-watch",
    }
    status, response_headers, _ = http(GITHUB_API, headers=headers)
    if status in {401, 403}:
        return False, parse_expiry(credential.get("expires_at")), "github-invalid"
    if status >= 300:
        raise RuntimeError(f"GitHub API returned HTTP {status}.")
    expires_at = parse_expiry(response_headers.get("github-authentication-token-expiration"))
    source = "github-header"
    if expires_at is None:
        expires_at = parse_expiry(credential.get("expires_at"))
        source = "configured"
    repository = (credential.get("ghcr_repository") or "").strip()
    if repository:
        username = credential.get("username") or "DrPeterPun"
        basic = base64.b64encode(f"{username}:{token}".encode()).decode()
        query = urllib.parse.urlencode(
            {"service": "ghcr.io", "scope": f"repository:{repository}:pull"}
        )
        ghcr_status, _, ghcr_body = http(
            f"{GHCR_TOKEN_URL}?{query}",
            headers={"Authorization": f"Basic {basic}", "User-Agent": "credential-watch"},
        )
        if ghcr_status in {401, 403}:
            return False, expires_at, "ghcr-invalid"
        if ghcr_status >= 300:
            raise RuntimeError(f"GHCR token endpoint returned HTTP {ghcr_status}.")
        try:
            payload = json.loads(ghcr_body.decode() or "{}")
        except json.JSONDecodeError:
            payload = {}
        if not payload.get("token"):
            return False, expires_at, "ghcr-invalid"
    return True, expires_at, source


def send_discord(content: str, http: HttpFn = http_request) -> None:
    url = (os.environ.get("DISCORD_NOTIFY_URL") or "").rstrip("/")
    token = (os.environ.get("DISCORD_NOTIFY_TOKEN") or "").strip()
    recipient = (os.environ.get("DISCORD_RECIPIENT_ID") or "148209061207343104").strip()
    if not url:
        raise RuntimeError("DISCORD_NOTIFY_URL is not configured.")
    if not token:
        raise RuntimeError("DISCORD_NOTIFY_TOKEN is not configured.")
    payload = json.dumps(
        {"recipient_id": recipient, "content": content, "embeds": []}
    ).encode()
    status, _, body = http(
        f"{url}/v1/messages",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        body=payload,
    )
    if status >= 300:
        detail = body.decode("utf-8", errors="replace")[:200]
        raise RuntimeError(f"Discord notify returned HTTP {status}: {detail}")


def evaluate_credential(
    credential: dict[str, Any],
    *,
    username: str,
    secret_value: str,
    now: datetime,
    sent: dict[str, str],
    http: HttpFn = http_request,
) -> tuple[str | None, datetime | None, dict[str, str], str]:
    kind = credential.get("kind") or "static"
    invalid = False
    expires_at = parse_expiry(credential.get("expires_at"))
    source = "configured"
    if kind == "github-pat":
        check_credential = dict(credential)
        if username and not check_credential.get("username"):
            check_credential["username"] = username
        valid, expires_at, source = check_github_pat(secret_value, check_credential, http=http)
        invalid = not valid
    fingerprint = expires_at.isoformat() if expires_at else "none"
    if sent.get("fingerprint") and sent.get("fingerprint") != fingerprint:
        sent = {}
    sent = dict(sent)
    sent["fingerprint"] = fingerprint
    reason = notify_reason(invalid=invalid, expires_at=expires_at, now=now, sent=sent)
    return reason, expires_at, sent, source


def run(
    *,
    credentials_path: str,
    cluster: ClusterClient | None = None,
    http: HttpFn = http_request,
    now: datetime | None = None,
    dry_run: bool = False,
) -> int:
    now = now or utcnow()
    cluster = cluster or ClusterClient(http=http)
    credentials = load_credentials(credentials_path)
    state = cluster.load_state()
    failures = 0
    for credential in credentials:
        name = credential["name"]
        secrets_seen: list[str] = []
        try:
            secret = cluster.get_secret(credential["secret_namespace"], credential["secret_name"])
            username, secret_value = decode_secret_value(secret, credential)
            secrets_seen = [secret_value]
            previous = dict((state.get("credentials") or {}).get(name) or {})
            reason, expires_at, sent, source = evaluate_credential(
                credential,
                username=username,
                secret_value=secret_value,
                now=now,
                sent=previous,
                http=http,
            )
            expiry_text = format_expiry(expires_at) if expires_at else "unknown"
            print(f"{name}: source={source} expires={expiry_text} reason={reason or 'none'}")
            if reason:
                message = build_message(
                    credential, reason=reason, expires_at=expires_at, now=now
                )
                if dry_run or os.environ.get("DRY_RUN") == "1":
                    print(message)
                else:
                    send_discord(message, http=http)
                sent = mark_sent(sent, reason, now)
            state.setdefault("credentials", {})[name] = sent
        except Exception as exc:  # noqa: BLE001 — CronJob should continue to the next credential
            failures += 1
            print(f"{name}: error: {redact(str(exc), secrets_seen)}", file=sys.stderr)
    cluster.save_state(state)
    return 1 if failures else 0


def main() -> int:
    path = os.environ.get("CREDENTIALS_PATH", "/config/credentials.json")
    dry_run = os.environ.get("DRY_RUN") == "1"
    return run(credentials_path=path, dry_run=dry_run)


if __name__ == "__main__":
    sys.exit(main())
