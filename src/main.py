"""异地恋每日推送入口：组装数据并发送微信测试号模板消息。"""

from __future__ import annotations

import json
import os
import sys
from datetime import date

from daily_content import (
    ENGLISH_LINE_MAX,
    LOVE_LINE_MAX,
    choose_line,
    contains_forbidden_note_label,
    parse_config,
)
from dates import local_now_str, local_today, love_days, meet_status
from deepseek_line import GENERATED_LINE_MAX, GENERATED_MAX_LINES, generate_love_line
from send_hold import hold_applies, preview_hold, wait_for_send_time
from shanghai_whats_new import compose_same_city_meet_days, is_shanghai_mode
from special_days import get_quoted_line, get_special_fact, is_valid_quoted_line
from weather import brief_weather, weather_source
from wechat import MEET_DAYS_MAX, build_template_data, send_template


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


class ConfigError(ValueError):
    """安全配置错误；消息不得包含凭据值。"""


def resolve_send_mode() -> str:
    """解析发送模式；缺失时默认 dry-run，未知值拒绝运行。"""
    mode = _env("SEND_MODE", "dry-run").lower()
    if mode not in {"dry-run", "live"}:
        raise ConfigError("SEND_MODE 只能是 dry-run 或 live")
    return mode


def validate_send_context(mode: str, slot: str) -> None:
    """真发仅允许独立的手动确认或对应收件人已启用的定时上下文。"""
    if slot not in {"cn", "us"}:
        raise ConfigError("PUSH_SLOT 只能是 cn 或 us")
    if mode != "live":
        return
    recipient = os.getenv("LIVE_RECIPIENT")
    allowed = {
        "self": ("us", "SEND_SELF_ONCE"),
        "cn": ("cn", "SEND_CN_ONCE"),
        "both": ("cn", None),
    }
    if recipient not in allowed:
        raise ConfigError("live 需要明确的 LIVE_RECIPIENT=self、cn 或 both")
    expected_slot, expected_confirmation = allowed[recipient]
    if slot != expected_slot:
        raise ConfigError("live 收件角色与 PUSH_SLOT 不匹配")
    # 防误操作门禁：定时发送与受控手动发送的条件彼此独立。
    if os.getenv("GITHUB_ACTIONS") != "true":
        raise ConfigError("阶段 C 的 live 仅允许由 GitHub Actions 受控触发")
    if recipient == "both":
        claimed_day = os.getenv("DAILY_CLAIM_DATE")
        if (
            os.getenv("DAILY_CLAIM_CREATED") != "true"
            or claimed_day != local_today("Asia/Shanghai").isoformat()
            or os.getenv("ENABLE_CN_DAILY") != "1"
            or os.getenv("ENABLE_SELF_DAILY") != "1"
        ):
            raise ConfigError("双人真发 claim 或开关不符合门禁")
        if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
            expected_dispatch = {
                "GITHUB_REPOSITORY": "carloshuangspec/wechat-ldr-daily-push",
                "GITHUB_REF": "refs/heads/main",
                "GITHUB_ACTOR": "carloshuangspec",
                "GITHUB_TRIGGERING_ACTOR": "carloshuangspec",
                "GITHUB_RUN_ATTEMPT": "1",
                "LIVE_DISPATCH_MODE": "daily-both",
                "LIVE_DISPATCH_SLOT": "both",
                "LIVE_DISPATCH_DATE": claimed_day,
            }
            if any(os.getenv(name) != value for name, value in expected_dispatch.items()):
                raise ConfigError("双人手动真发上下文不符合门禁")
            return
    if os.getenv("GITHUB_EVENT_NAME") == "schedule":
        expected_schedule = {
            "GITHUB_EVENT_SCHEDULE": "0 9 * * *",
            "GITHUB_REPOSITORY": "carloshuangspec/wechat-ldr-daily-push",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_RUN_ATTEMPT": "1",
        }
        if any(os.getenv(name) != value for name, value in expected_schedule.items()):
            raise ConfigError("定时真发上下文不符合门禁")
        cn_enabled = os.getenv("ENABLE_CN_DAILY") == "1"
        self_enabled = os.getenv("ENABLE_SELF_DAILY") == "1"
        allowed_switches = {
            "cn": cn_enabled and not self_enabled,
            "self": self_enabled and not cn_enabled,
            "both": cn_enabled and self_enabled,
        }
        if not allowed_switches[recipient]:
            raise ConfigError("定时收件人开关不符合门禁")
        return

    if recipient == "both":
        raise ConfigError("双人真发只允许已 claim 的定时或手动事件")

    if os.getenv("LIVE_CONFIRMATION") != expected_confirmation:
        raise ConfigError("live 缺少精确确认短语")

    expected = {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REPOSITORY": "carloshuangspec/wechat-ldr-daily-push",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_ACTOR": "carloshuangspec",
        "GITHUB_TRIGGERING_ACTOR": "carloshuangspec",
        "GITHUB_RUN_ATTEMPT": "1",
    }
    if any(_env(name) != value for name, value in expected.items()):
        raise ConfigError("GitHub Actions 真发上下文不符合阶段 C 门禁")


def resolve_openid() -> str:
    """按已选角色解析专用 OpenID，不使用通用或另一位接收者回退。"""
    recipient = os.getenv("LIVE_RECIPIENT")
    slot = os.getenv("PUSH_SLOT")
    if (recipient, slot) == ("self", "us"):
        name = "WECHAT_OPENID_SELF"
    elif (recipient, slot) == ("cn", "cn"):
        name = "WECHAT_OPENID_CN"
    else:
        raise ConfigError("live 收件角色与 PUSH_SLOT 不匹配")
    oid = _env(name)
    if not oid:
        raise ConfigError(f"缺少 {name}")
    return oid


def validate_live_configuration() -> list[tuple[str, str]]:
    """在任何天气、DeepSeek 或微信请求之前验证真发配置。"""
    missing = [
        name
        for name in ("WECHAT_APP_ID", "WECHAT_APP_SECRET", "WECHAT_TEMPLATE_ID")
        if not _env(name)
    ]
    if missing:
        raise ConfigError("缺少微信真发必填配置")
    if os.getenv("LIVE_RECIPIENT") == "both":
        cn_openid = _env("WECHAT_OPENID_CN")
        self_openid = _env("WECHAT_OPENID_SELF")
        if not cn_openid or not self_openid:
            raise ConfigError("双人真发缺少收件人 OpenID")
        if cn_openid == self_openid:
            raise ConfigError("双人真发需要两个不同的 OpenID")
        return [("cn", cn_openid), ("self", self_openid)]
    return [(os.environ["LIVE_RECIPIENT"], resolve_openid())]


def build_payload_fields() -> dict[str, str]:
    city_a = _env("CITY_A", "Ann Arbor")
    city_b = _env("CITY_B", "Shanghai")
    if not city_a.isascii() or not city_b.isascii():
        raise ConfigError("CITY_A/CITY_B must use English names")
    tz_a = _env("CITY_A_TZ", "America/Detroit")
    tz_b = _env("CITY_B_TZ", "Asia/Shanghai")

    love_start = _env("LOVE_START_DATE")
    next_meet = _env("NEXT_MEET_DATE")
    if not love_start:
        raise SystemExit("缺少 LOVE_START_DATE (YYYY-MM-DD)")
    if not next_meet:
        raise SystemExit("缺少 NEXT_MEET_DATE (YYYY-MM-DD)")

    slot = _env("PUSH_SLOT").lower()
    if slot not in {"cn", "us"}:
        raise ConfigError("PUSH_SLOT 只能是 cn 或 us")
    known_start = date.fromisoformat(
        _env("KNOWN_START_DATE", "2019-09-02")
    ).isoformat()
    # 配对快照始终绑定 Shanghai 的 claim 日；独立槽位保持各自城市时区。
    paired_delivery = os.getenv("LIVE_RECIPIENT") == "both"
    today = local_today("Asia/Shanghai" if paired_delivery else (tz_b if slot == "cn" else tz_a))
    if (
        paired_delivery
        and _env("SEND_MODE", "dry-run").lower() == "live"
        and today.isoformat() != os.getenv("DAILY_CLAIM_DATE")
    ):
        raise ConfigError("双人真发 claim 日期不符合 Shanghai 当日")
    known_days = love_days(known_start, today=today)
    # 上海同城模式（2026-12-31 至 2027-01-17）：仅 CN 槽位/双端路径生效。
    shanghai_mode = slot == "cn" and is_shanghai_mode(today)
    config = parse_config(os.getenv("DAILY_MESSAGE_CONFIG", "")) if slot == "cn" else None
    exact, theme, _, override_status = choose_line(config, today)
    if slot == "cn":
        print(f"shanghai_day={today.isoformat()} override_status={override_status}", file=sys.stderr)

    if shanghai_mode:
        # 同城模式 A、B 两行同为上海：只取一份天气与时钟，少一个外部依赖。
        weather_b = brief_weather(city_b)
        weather_a = weather_b
        time_b = local_now_str(tz_b)
        time_a = time_b
    else:
        weather_a = brief_weather(city_a)
        weather_b = brief_weather(city_b)
        # Compute local clocks before generation so DeepSeek can use dayparts.
        time_a = local_now_str(tz_a)
        time_b = local_now_str(tz_b)
    # special_fact 只在生成路径有值；exact 手写路径为 None。
    special_fact = None
    # Quoted schedule: a listed date wins over generation.
    quoted = get_quoted_line(today)
    if exact is not None:
        short_line = exact
        print("line_source=manual", file=sys.stderr)
    elif quoted is not None:
        short_line = quoted
        print("line_source=quoted", file=sys.stderr)
    else:
        # 特殊日事实只在生成路径计算：在 theme/exact 选择之后、
        # 调用生成器之前传入；手动 exact 路径保持原样不动。
        special_fact = get_special_fact(
            today,
            date.fromisoformat(love_start),
            date.fromisoformat(next_meet) if next_meet else None,
            date.fromisoformat(known_start),
        )
        short_line = generate_love_line(
            theme=theme,
            time_a=time_a,
            time_b=time_b,
            weather_a=weather_a,
            weather_b=weather_b,
            special_fact=special_fact,
            # 同城普通日小信换温柔日常风格；特殊日长诗保持原风格路径。
            same_city=shanghai_mode and not special_fact,
        )
    if exact is not None:
        if (
            not isinstance(short_line, str)
            or not 1 <= len(short_line) <= ENGLISH_LINE_MAX
            or not short_line.isascii()
            or not short_line.isprintable()
            or contains_forbidden_note_label(short_line)
        ):
            raise ConfigError("Invalid English love line")
    elif quoted is not None:
            if not is_valid_quoted_line(short_line):
                raise ConfigError("Invalid English love line")
    else:
        # 生成内容放宽：总上限 200 字符、允许换行（最多 4 行），
        # 仍须 ASCII、无省略号、内容完整；其他校验保持不变。
        if (
            not isinstance(short_line, str)
            or not 1 <= len(short_line) <= GENERATED_LINE_MAX
            or not short_line.isascii()
            or len(short_line.split("\n")) > GENERATED_MAX_LINES
            or any(not ch.isprintable() and ch != "\n" for ch in short_line)
            or contains_forbidden_note_label(short_line)
            or "..." in short_line
            or "…" in short_line
        ):
            raise ConfigError("Invalid English love line")
    # Mirror the complete line beside the countdown, never an unfinished excerpt.
    # This is the field the test-account phone card has actually shown.
    love_line = short_line
    if exact is not None and len(love_line) > LOVE_LINE_MAX:
        raise ConfigError("Love line exceeds template limit")
    if exact is None and len(love_line) > GENERATED_LINE_MAX:
        raise ConfigError("Love line exceeds template limit")
    countdown = meet_status(next_meet, today=today)
    # Preserve a manual exact verbatim in love_line; only trim incidental edge
    # spaces on the mirrored version, then reject rather than abbreviate.
    visible_line = short_line.strip()
    if not visible_line:
        raise ConfigError("Love line has no visible text")
    # 特殊日（生成路径且 special_fact 非空）：把换行折叠为 " / " 后，将完整小诗
    # 镜像进 meet_days——这是目前唯一被证实在手机卡片上可见的诗句位置。
    # 预算放宽到 MEET_DAYS_MAX（220，见 wechat.py）：200 字符生成上限 + 换行折叠
    # 最多 +6 + 倒计时与 " | " 最多 14；love_line 仍写入原文，不截断。
    # 普通日与手写 exact 路径的原有 64 字符预算完全不变。
    # Quoted lines get the same full-text mirror treatment; single line, no folding.
    if shanghai_mode:
        # 同城版：Same city 天数 + What's new 诗意场景 + 小信镜像；
        # 超预算由 compose 内部省略场景，绝不截断、绝不阻塞发送。
        meet_days = compose_same_city_meet_days(today, weather_b, visible_line)
        mirrored = meet_days
    elif quoted is not None or exact is None and special_fact:
        mirror_text = " / ".join(visible_line.split("\n"))
        mirror_limit = MEET_DAYS_MAX
        mirrored = f"{countdown} | {mirror_text}"
        meet_days = mirrored if len(mirrored) <= mirror_limit else (countdown or "")
    else:
        mirror_text = visible_line
        mirror_limit = LOVE_LINE_MAX
        mirrored = f"{countdown} | {mirror_text}"
        meet_days = mirrored if len(mirrored) <= mirror_limit else (countdown or "")
    if shanghai_mode:
        pass
    elif exact is not None:
        available = LOVE_LINE_MAX - len(countdown) - len(" | ")
        if available < 1:
            raise ConfigError("Meeting field has no room for the love line")
        if len(visible_line) > available:
            raise ConfigError("Love line exceeds visible meeting field")
        meet_days = mirrored
    # 可观测性：只打元数据（字符数、行数、是否特殊日、meet_days 是否为全文镜像），绝不打印正文。
    line_count = len(short_line.split("\n"))
    print(
        f"line_meta chars={len(short_line)} lines={line_count} "
        f"special_day={exact is None and bool(special_fact)} "
        f"meet_days_mirrored={meet_days == mirrored}",
        file=sys.stderr,
    )

    greeting = f"Known: ≈{known_days} days"
    if len(greeting) > 20:
        greeting = f"Known ≈{known_days}d"
    if len(greeting) > 20:
        raise ConfigError("Known greeting exceeds template limit")

    ld = love_days(love_start, today=today)
    fields = {
        "greeting": greeting,
        "city_a": city_b if shanghai_mode else city_a,
        "time_a": time_a,
        "weather_a": weather_a,
        "city_b": city_b,
        "time_b": time_b,
        "weather_b": weather_b,
        "love_days": f"{ld} day" if ld == 1 else f"{ld} days",
        "meet_days": meet_days,
        "love_line": love_line,
        "weather_source": weather_source(),
    }
    for key, value in fields.items():
        if key == "greeting":
            # ≈ is allowed only in the fixed Known greeting text.
            valid = value.replace("≈", "").isascii()
        elif key in {"weather_a", "weather_b"}:
            valid = value.replace("°", "").isascii()
        else:
            valid = value.isascii()
        if not valid:
            raise ConfigError("Message contains non-English characters")
    return fields


def apply_send_hold(mode: str) -> None:
    """仅 LIVE Both daily-both 等待；预览 both 只记录；其他模式不做任何事。"""
    try:
        if hold_applies(mode):
            wait_for_send_time(os.getenv("DAILY_CLAIM_DATE"))
        elif mode == "dry-run" and os.getenv("LIVE_RECIPIENT") == "both":
            preview_hold()
    except Exception:
        # 等待逻辑异常时绝不阻塞：立即发送（门禁已全部通过）。
        print("send_hold=skipped reason=error", file=sys.stderr, flush=True)


def main() -> int:
    try:
        mode = resolve_send_mode()
        raw_slot = os.getenv("PUSH_SLOT") or ""
        slot = raw_slot.strip().lower()
        validate_send_context(mode, raw_slot if mode == "live" else slot)
        recipients = validate_live_configuration() if mode == "live" else []
    except ConfigError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2

    try:
        fields = build_payload_fields()
        template_data = build_template_data(fields)
        if any(
            template_data[key]["value"] != fields[key]
            for key in ("meet_days", "love_line")
        ):
            raise ConfigError("Meeting or love line was not rendered intact")
    except SystemExit:
        raise
    except Exception:
        print("组装数据失败（详情已隐藏）", file=sys.stderr)
        return 1

    try:
        if (
            mode == "live"
            and os.getenv("LIVE_RECIPIENT") == "both"
            and local_today("Asia/Shanghai").isoformat() != os.getenv("DAILY_CLAIM_DATE")
        ):
            raise ConfigError("双人真发日期已变化，已停止发送")
    except ConfigError as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return 2

    # 所有校验与内容生成完成后、紧挨微信发送之前：daily-both 对齐 09:00:00 Shanghai。
    apply_send_hold(mode)

    if mode == "dry-run":
        payload_preview = {
            "touser": "(dry-run; WeChat credentials not loaded)",
            "template_id": "(dry-run; WeChat credentials not loaded)",
            "data": template_data,
            "meta": {
                "push_slot": slot,
                "send_mode": mode,
                "qweather_key_set": bool(_env("QWEATHER_KEY")),
                "qweather_host_set": bool(_env("QWEATHER_API_HOST")),
                "deepseek_key_set": bool(_env("DEEPSEEK_API_KEY")),
            },
        }
        print(json.dumps(payload_preview, ensure_ascii=False, indent=2))
        print("SEND_MODE=dry-run：已跳过发送。", file=sys.stderr)
        return 0

    for role, openid in recipients:
        try:
            result = send_template(openid=openid, data=template_data)
            safe_result = {
                "ok": True,
                "errcode": result["errcode"],
                "msgid": result["msgid"],
            }
            if len(recipients) == 2:
                safe_result["recipient"] = role
            print(json.dumps(safe_result, ensure_ascii=False), flush=True)
        except Exception:
            role_note = f" recipient={role}" if len(recipients) == 2 else ""
            print(f"发送失败（详情已脱敏）{role_note}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
