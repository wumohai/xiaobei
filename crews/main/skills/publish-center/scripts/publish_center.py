#!/usr/bin/env python3
"""多平台内容发布中心的小贝客户端。

身份只能来自受信运行环境中的 personal API key；不接受命令行、稿件或 AI
自报的用户身份。route 只解析本次选择；其他命令只访问团队的发布中心。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SAFE_CODES = {
    "FORBIDDEN",
    "INVALID_INPUT",
    "NOT_FOUND",
    "CONFLICT",
    "UNAUTHORIZED",
    "UNAVAILABLE",
    "DUPLICATE",
    "CONFIRMATION_REQUIRED",
    "PAST_SCHEDULE",
}
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_INPUT_BYTES = 4 * 1024 * 1024


class CliError(Exception):
    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


class RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def fail(code: str, message: str | None = None) -> None:
    raise CliError(code, message)


def validate_base_url(raw: str | None) -> str:
    value = (raw or "").strip()
    if not value:
        fail("PUBLISH_CENTER_NOT_CONFIGURED", "未配置发布中心地址，请联系管理员。")
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        fail("PUBLISH_CENTER_URL_INVALID", "发布中心地址无效。")
    loopback = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if (
        parsed.scheme not in {"https", "http"}
        or (parsed.scheme == "http" and not loopback)
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        fail("PUBLISH_CENTER_URL_INVALID", "发布中心必须使用 HTTPS 地址。")
    del port
    return value.rstrip("/")


def validate_api_key(raw: str | None) -> str:
    value = (raw or "").strip()
    if not value or len(value) > 4096 or any(ch.isspace() for ch in value):
        fail("PUBLISH_CENTER_KEY_MISSING", "当前运行身份没有可用的个人 API Key，请联系管理员配置。")
    return value


class CenterClient:
    def __init__(self) -> None:
        self.base_url = validate_base_url(os.environ.get("PUBLISH_CENTER_URL"))
        self.api_key = validate_api_key(os.environ.get("PUBLISH_CENTER_API_KEY"))
        timeout_raw = os.environ.get("PUBLISH_CENTER_TIMEOUT_SECONDS", "30").strip()
        try:
            self.timeout = int(timeout_raw)
        except ValueError:
            fail("PUBLISH_CENTER_TIMEOUT_INVALID", "PUBLISH_CENTER_TIMEOUT_SECONDS 必须是整数秒数。")
        if not 5 <= self.timeout <= 120:
            fail("PUBLISH_CENTER_TIMEOUT_INVALID", "PUBLISH_CENTER_TIMEOUT_SECONDS 只接受 5–120。")
        self.opener = urllib.request.build_opener(RefuseRedirect())

    def call(self, method: str, params: dict[str, Any]) -> Any:
        url = f"{self.base_url}/api/publish/v1/{method}"
        body = json.dumps(params, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(body) > MAX_INPUT_BYTES:
            fail("INVALID_INPUT", "提交内容超过客户端大小上限。")
        request = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read(64 * 1024)
            except Exception:  # noqa: BLE001
                raw = b""
            code = "UNAVAILABLE"
            try:
                parsed = json.loads(raw.decode("utf-8"))
                candidate = parsed.get("error", {}).get("code")
                if isinstance(candidate, str) and candidate in SAFE_CODES:
                    code = candidate
            except Exception:  # noqa: BLE001
                pass
            if exc.code == 401:
                code = "UNAUTHORIZED"
            elif exc.code == 403:
                code = "FORBIDDEN"
            elif exc.code == 404 and code == "UNAVAILABLE":
                code = "NOT_FOUND"
            raise CliError(code, hint_for(code)) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise CliError("UNAVAILABLE", hint_for("UNAVAILABLE")) from None
        if len(raw) > MAX_RESPONSE_BYTES:
            fail("UNAVAILABLE", "发布中心响应超过客户端上限。")
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            fail("UNAVAILABLE", "发布中心返回了无法识别的响应。")


def hint_for(code: str) -> str:
    return {
        "UNAUTHORIZED": "个人凭据无效、已撤销或已过期。",
        "FORBIDDEN": "当前个人身份或授权范围不能执行该操作。",
        "INVALID_INPUT": "参数或内容不符合发布中心要求。",
        "NOT_FOUND": "记录不存在，或发布中心尚未启用。",
        "CONFLICT": "操作与当前状态冲突，请先查询最新状态。",
        "DUPLICATE": "相同成品近期已提交到同一账号，请先核对已有任务。",
        "CONFIRMATION_REQUIRED": "确认已过期或输入发生变化，请重新预检确认。",
        "PAST_SCHEDULE": "计划时间已经过去，请重新预检。",
        "UNAVAILABLE": "发布中心暂时不可用，结果未知时请先查询，不要直接重发。",
    }.get(code, code)


def state_dir() -> Path:
    configured = os.environ.get("PUBLISH_CENTER_STATE_DIR", "").strip()
    root = Path(configured).expanduser() if configured else Path.home() / ".openclaw" / "publish-center"
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        try:
            os.chmod(temp_name, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def read_json(path: Path) -> Any:
    try:
        if path.stat().st_size > MAX_RESPONSE_BYTES:
            fail("INVALID_INPUT", f"文件过大: {path.name}")
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail("NOT_FOUND", f"找不到文件: {path.name}")
    except (OSError, UnicodeError, json.JSONDecodeError):
        fail("INVALID_INPUT", f"无法读取 JSON 文件: {path.name}")


def digest_key(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def confirmations_dir() -> Path:
    return state_dir() / "confirmations"


def batches_dir() -> Path:
    return state_dir() / "batches"


def receipts_dir() -> Path:
    return state_dir() / "receipts"


def confirmation_path(confirmation_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{24}", confirmation_id):
        fail("INVALID_INPUT", "confirmation-id 格式不正确。")
    return confirmations_dir() / f"{confirmation_id}.json"


def receipt_path(space_id: str, target_id: str) -> Path:
    return receipts_dir() / f"{digest_key('receipt', space_id, target_id)}.json"


def require_space(args: argparse.Namespace) -> str:
    value = getattr(args, "space", None)
    if value is None:
        value = os.environ.get("PUBLISH_CENTER_SPACE_ID")
    value = (value or "").strip()
    if not value:
        fail("INVALID_INPUT", "缺少 --space，且未配置 PUBLISH_CENTER_SPACE_ID。")
    return value


def require_text(value: Any, code: str = "INVALID_INPUT") -> str:
    if not isinstance(value, str) or not value.strip():
        fail(code)
    return value


def load_article_file(path: Path, title: str | None) -> dict[str, Any]:
    try:
        size = path.stat().st_size
        if size > MAX_INPUT_BYTES:
            fail("INVALID_INPUT", "稿件文件过大。")
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        fail("INVALID_INPUT", f"稿件文件不存在: {path}")
    except OSError:
        fail("INVALID_INPUT", f"无法读取稿件文件: {path}")

    if path.suffix.lower() == ".json" or text.lstrip().startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            fail("INVALID_INPUT", "稿件 JSON 无法解析。")
        if not isinstance(data, dict) or set(data) != {"title", "body", "media"}:
            fail("INVALID_INPUT", "稿件 JSON 只接受 title、body、media。")
        return data

    metadata: dict[str, Any] = {}
    body = text
    if text.startswith("---\n") or text.startswith("---\r\n"):
        lines = text.splitlines(keepends=True)
        closing = None
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                closing = index
                break
        if closing is None:
            fail("INVALID_INPUT", "Markdown frontmatter 缺少结束分隔线。")
        frontmatter = "".join(lines[1:closing])
        body = "".join(lines[closing + 1 :])
        try:
            import yaml  # PyYAML 已在仓根 requirements.txt 统一声明

            loaded = yaml.safe_load(frontmatter) or {}
        except Exception:  # noqa: BLE001
            fail("INVALID_INPUT", "Markdown frontmatter 无法解析。")
        if not isinstance(loaded, dict):
            fail("INVALID_INPUT", "Markdown frontmatter 必须是对象。")
        metadata = loaded
    article_title = title if title is not None else metadata.pop("title", None)
    media = metadata.pop("media", [])
    if metadata:
        fail("INVALID_INPUT", "Markdown frontmatter 只支持 title、media。")
    require_text(article_title)
    if not isinstance(media, list) or not all(isinstance(item, str) and item for item in media):
        fail("INVALID_INPUT", "media 必须是团队媒体 ID 字符串数组。")
    if not isinstance(body, str) or not body.strip():
        fail("INVALID_INPUT", "正文不能为空。")
    return {"title": article_title, "body": body, "media": media}


def export_markdown(version: dict[str, Any]) -> str:
    title = require_text(version.get("title"))
    body = require_text(version.get("body"))
    media = version.get("media")
    if not isinstance(media, list) or not all(isinstance(item, str) for item in media):
        fail("UNAVAILABLE")
    lines = ["---", "title: " + json.dumps(title, ensure_ascii=False)]
    if media:
        lines.append("media:")
        lines.extend("  - " + json.dumps(item, ensure_ascii=False) for item in media)
    else:
        lines.append("media: []")
    lines.extend(["---", body])
    return "\n".join(lines).rstrip() + "\n"


def merge_receipt(previous: dict[str, Any], status: dict[str, Any]) -> dict[str, Any]:
    record = previous
    record["targetId"] = status.get("targetId") or record.get("targetId")
    record["lastObservedAt"] = now_iso()
    record["latestStatus"] = status
    receipt = record.setdefault("receipt", {})
    for field in ("workId", "link", "availability", "observedAt", "completedAt", "scheduledAt"):
        value = status.get(field)
        if value is not None and value != "":
            receipt[field] = value
    observations = record.setdefault("observations", [])
    summary = {
        key: status.get(key)
        for key in ("state", "reason", "stopped", "workId", "link", "availability", "observedAt", "completedAt")
        if key in status
    }
    if not observations or observations[-1].get("summary") != summary:
        observations.append({"at": now_iso(), "summary": summary})
    return record


def persist_status(space_id: str, status: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(status, dict) or not isinstance(status.get("targetId"), str) or not status["targetId"]:
        fail("UNAVAILABLE")
    path = receipt_path(space_id, status["targetId"])
    previous: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("targetId") == status["targetId"] and loaded.get("spaceId") == space_id:
                previous = loaded
        except (OSError, UnicodeError, json.JSONDecodeError):
            # 保留原文件不覆盖，先让受信人员核查；不用损坏缓存推断发布结果。
            fail("CONFLICT", "本地回执文件无法解析，未覆盖；请先核查。")
    record = merge_receipt(previous, status)
    record["spaceId"] = space_id
    record.setdefault("firstSeenAt", record["lastObservedAt"])
    atomic_write_json(path, record)
    return record


def command_upload(client: CenterClient, args: argparse.Namespace) -> Any:
    space_id = require_space(args)
    if space_id != "company":
        fail("FORBIDDEN")
    path = Path(args.file)
    try:
        if path.is_symlink() or not path.is_file():
            fail("INVALID_INPUT")
        with path.open("rb") as stream:
            data = stream.read(1024 * 1024 + 1)
    except OSError:
        fail("INVALID_INPUT")
    if len(data) > 1024 * 1024:
        fail("INVALID_INPUT")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        fail("INVALID_INPUT")
    data_url = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
    result = client.call("upload", {"spaceId": space_id, "dataUrl": data_url})
    if not isinstance(result, dict):
        fail("UNAVAILABLE")
    return {"id": require_text(result.get("id"), "UNAVAILABLE")}


def command_accounts(client: CenterClient, args: argparse.Namespace) -> Any:
    return client.call("accounts", {"spaceId": require_space(args)})


def command_search(client: CenterClient, args: argparse.Namespace) -> Any:
    if not isinstance(args.query, str):
        fail("INVALID_INPUT")
    return client.call("search", {"spaceId": require_space(args), "query": args.query})


def command_read(client: CenterClient, args: argparse.Namespace) -> Any:
    return client.call("read", {"spaceId": require_space(args), "versionId": require_text(args.version)})


def command_export(client: CenterClient, args: argparse.Namespace) -> Any:
    version = client.call("read", {"spaceId": require_space(args), "versionId": require_text(args.version)})
    if not isinstance(version, dict):
        fail("UNAVAILABLE")
    content = export_markdown(version)
    path = Path(args.output).expanduser().resolve()
    if path.exists() and not args.force:
        fail("CONFLICT", f"导出目标已存在，未覆盖: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return {"ok": True, "output": str(path), "versionId": version.get("id"), "articleId": version.get("articleId")}


def command_save(client: CenterClient, args: argparse.Namespace) -> Any:
    path = Path(args.file).expanduser().resolve()
    article = load_article_file(path, args.title)
    params: dict[str, Any] = {"spaceId": require_space(args), "article": article}
    if args.previous is not None:
        params["previousVersionId"] = require_text(args.previous)
    return client.call("save", params)


def command_prepare(client: CenterClient, args: argparse.Namespace) -> Any:
    space_id = require_space(args)
    targets_path = Path(args.targets).expanduser().resolve()
    targets = read_json(targets_path)
    if not isinstance(targets, list) or not targets:
        fail("INVALID_INPUT", "--targets 文件必须是本次要提交的目标数组。")
    idempotency_key = args.idempotency_key or str(uuid.uuid4())
    if (
        not isinstance(idempotency_key, str)
        or not idempotency_key.strip()
        or idempotency_key.strip() != idempotency_key
        or len(idempotency_key) > 200
    ):
        fail("INVALID_INPUT", "idempotency key 无效。")
    prepared = client.call("prepare", {"spaceId": space_id, "targets": targets})
    if not isinstance(prepared, dict):
        fail("UNAVAILABLE")
    confirmation = prepared.get("confirmation")
    confirmation_id = None
    if isinstance(confirmation, str) and confirmation:
        confirmation_id = digest_key("confirmation", confirmation)[:24]
        state = {
            "confirmationId": confirmation_id,
            "confirmation": confirmation,
            "spaceId": space_id,
            "requestTargets": targets,
            "prepared": prepared,
            "idempotencyKey": idempotency_key,
            "createdAt": now_iso(),
            "batch": None,
        }
        atomic_write_json(confirmation_path(confirmation_id), state)
    return {**prepared, "confirmationId": confirmation_id}


def command_submit(client: CenterClient, args: argparse.Namespace) -> Any:
    confirmation_id = args.confirmation_id
    path = confirmation_path(confirmation_id)
    state = read_json(path)
    if (
        not isinstance(state, dict)
        or state.get("confirmationId") != confirmation_id
        or not isinstance(state.get("confirmation"), str)
        or not isinstance(state.get("requestTargets"), list)
        or not isinstance(state.get("spaceId"), str)
        or not isinstance(state.get("idempotencyKey"), str)
    ):
        fail("INVALID_INPUT", "本地确认记录不完整，请重新预检。")
    receipt = client.call(
        "submit",
        {
            "spaceId": state["spaceId"],
            "targets": state["requestTargets"],
            "confirmation": state["confirmation"],
            "idempotencyKey": state["idempotencyKey"],
        },
    )
    if not isinstance(receipt, dict) or not isinstance(receipt.get("batchId"), str):
        fail("UNAVAILABLE")
    targets = receipt.get("targets")
    if not isinstance(targets, list):
        fail("UNAVAILABLE")
    normalized = []
    for item in targets:
        if not isinstance(item, dict) or not isinstance(item.get("targetId"), str) or not item["targetId"]:
            fail("UNAVAILABLE")
        normalized.append(
            {
                "targetId": item["targetId"],
                "accountId": item.get("accountId"),
                "versionId": item.get("versionId"),
            }
        )
        receipt_file = receipt_path(state["spaceId"], item["targetId"])
        if not receipt_file.exists():
            atomic_write_json(
                receipt_file,
                {
                    "spaceId": state["spaceId"],
                    "targetId": item["targetId"],
                    "accountId": item.get("accountId"),
                    "versionId": item.get("versionId"),
                    "confirmationId": confirmation_id,
                    "firstSeenAt": now_iso(),
                    "submittedAt": now_iso(),
                    "receipt": {},
                    "observations": [],
                },
            )
    batch = {
        "batchId": receipt["batchId"],
        "spaceId": state["spaceId"],
        "confirmationId": confirmation_id,
        "idempotencyKey": state["idempotencyKey"],
        "targets": normalized,
        "submittedAt": now_iso(),
        "result": receipt,
    }
    atomic_write_json(batches_dir() / f"{digest_key('batch', receipt['batchId'])}.json", batch)
    if not isinstance(state.get("batch"), dict):
        state["batch"] = batch
        atomic_write_json(path, state)
    return {**receipt, "confirmationId": confirmation_id}


def command_status(client: CenterClient, args: argparse.Namespace) -> Any:
    space_id = require_space(args)
    target_id = require_text(args.target)
    status = client.call("status", {"spaceId": space_id, "targetId": target_id})
    if not isinstance(status, dict):
        fail("UNAVAILABLE")
    return persist_status(space_id, status)


def command_cancel(client: CenterClient, args: argparse.Namespace) -> Any:
    space_id = require_space(args)
    target_id = require_text(args.target)
    result = client.call("cancel", {"spaceId": space_id, "targetId": target_id})
    try:
        if isinstance(result, dict):
            persist_status(space_id, result)
    except CliError:
        # 取消已成功时，本地回执写入失败不改变服务端结果。
        pass
    return result


def read_local_receipts(space_id: str) -> list[dict[str, Any]]:
    directory = receipts_dir()
    if not directory.is_dir():
        return []
    result = []
    for path in sorted(directory.glob("*.json")):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if isinstance(value, dict) and value.get("spaceId") == space_id:
            result.append(value)
    return result


def command_receipts(client: CenterClient, args: argparse.Namespace) -> Any:
    space_id = require_space(args)
    if args.confirmation_id:
        state = read_json(confirmation_path(args.confirmation_id))
        batch = state.get("batch") if isinstance(state, dict) else None
        if not isinstance(batch, dict) or not isinstance(batch.get("targets"), list):
            fail("CONFLICT", "该确认尚未提交，不能同步目标回执。")
        if batch.get("spaceId") != space_id:
            fail("FORBIDDEN")
        target_ids = [item.get("targetId") for item in batch["targets"] if isinstance(item, dict)]
        if not all(isinstance(item, str) and item for item in target_ids):
            fail("INVALID_INPUT")
    elif args.target:
        target_ids = [require_text(args.target)]
    elif args.refresh:
        target_ids = [item["targetId"] for item in read_local_receipts(space_id) if isinstance(item.get("targetId"), str)]
    else:
        return read_local_receipts(space_id)
    records = []
    for target_id in target_ids:
        status = client.call("status", {"spaceId": space_id, "targetId": target_id})
        if not isinstance(status, dict):
            fail("UNAVAILABLE")
        records.append(persist_status(space_id, status))
    return records


def resolve_route(choices: list[str] | None) -> dict[str, str]:
    """只决定本次任务的通道，不联网、不落盘、不触发任何发布。"""
    if choices:
        if len(choices) != 1:
            fail("INVALID_INPUT", "一次任务只能选一个发布通道。")
        if choices[0] == "center":
            CenterClient()  # 复用本地配置校验，不请求接口，也不回退到原生通道。
        return {"via": choices[0]}
    if any(os.getenv(name, "").strip() for name in ("PUBLISH_CENTER_URL", "PUBLISH_CENTER_API_KEY")):
        fail("PUBLISH_ROUTE_REQUIRED", "这次用小贝原生发布，还是声浪 GEO 发布中心？")
    return {"via": "native"}


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # noqa: ANN201
        raise CliError("INVALID_INPUT", message)


def build_parser() -> argparse.ArgumentParser:
    parser = JsonArgumentParser(description="PromptRank 多平台内容发布中心（小贝客户端）")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=JsonArgumentParser)

    def add_space(item: argparse.ArgumentParser) -> None:
        item.add_argument("--space", help="发布中心空间 ID；省略时读取 PUBLISH_CENTER_SPACE_ID")

    item = sub.add_parser("route", help="仅检查本次发布通道，不执行发布")
    item.add_argument("--via", action="append", choices=("native", "center"), help="本次明确选择的通道")

    item = sub.add_parser("accounts", help="查看当前个人在该空间被分配的媒体账号")
    add_space(item)
    item.set_defaults(handler=command_accounts)

    item = sub.add_parser("upload", help="将本人选定的公司图片上传到发布中心，返回素材 ID")
    add_space(item)
    item.add_argument("--file", required=True)
    item.set_defaults(handler=command_upload)

    item = sub.add_parser("search", help="检索已授权的团队成品")
    add_space(item)
    item.add_argument("--query", required=True)
    item.set_defaults(handler=command_search)

    item = sub.add_parser("read", help="读取指定团队成品版本")
    add_space(item)
    item.add_argument("--version", required=True)
    item.set_defaults(handler=command_read)

    item = sub.add_parser("export-article", help="把团队版本导出为可编辑的 Markdown 草稿")
    add_space(item)
    item.add_argument("--version", required=True)
    item.add_argument("--output", required=True)
    item.add_argument("--force", action="store_true")
    item.set_defaults(handler=command_export)

    item = sub.add_parser("save", help="把经过确认的 Markdown 或 JSON 稿件存为新版本")
    add_space(item)
    item.add_argument("--file", required=True)
    item.add_argument("--previous", help="上一版本 ID，用于追加版本")
    item.add_argument("--title", help="覆盖无 frontmatter 的 Markdown 标题")
    item.set_defaults(handler=command_save)

    item = sub.add_parser("prepare", help="预检账号与内容，生成本次发布的确认")
    add_space(item)
    item.add_argument("--targets", required=True, help="目标 JSON 数组文件")
    item.add_argument("--idempotency-key", help="可选；默认生成并安全保存在本地确认记录中")
    item.set_defaults(handler=command_prepare)

    item = sub.add_parser("submit", help="提交已确认的同一批目标；重试时使用同一确认 ID")
    item.add_argument("--confirmation-id", required=True)
    item.set_defaults(handler=command_submit)

    item = sub.add_parser("status", help="查询并保存一个目标的最新回执")
    add_space(item)
    item.add_argument("--target", required=True)
    item.set_defaults(handler=command_status)

    item = sub.add_parser("cancel", help="仅取消服务端允许取消的目标")
    add_space(item)
    item.add_argument("--target", required=True)
    item.set_defaults(handler=command_cancel)

    item = sub.add_parser("receipts", help="读取本地独立回执，或按确认/目标刷新")
    add_space(item)
    item.add_argument("--confirmation-id")
    item.add_argument("--target")
    item.add_argument("--refresh", action="store_true")
    item.set_defaults(handler=command_receipts)
    return parser


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError):
            pass
    try:
        args = build_parser().parse_args()
        if args.command == "route":
            result = resolve_route(args.via)
        else:
            result = args.handler(CenterClient(), args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except CliError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        print(json.dumps({"ok": False, "error": {"code": "CANCELLED", "message": "已中断"}}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(130) from None
    except Exception:  # noqa: BLE001
        # 不输出堆栈或任何环境变量值。
        print(json.dumps({"ok": False, "error": {"code": "CLIENT_ERROR", "message": "客户端执行失败，请联系管理员核查。"}}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
