"""通知模块单元测试：URL 校验、脱敏、去重、通道发送与异步行为。

所有测试均使用注入的假执行器 / 假 HTTP 打开器 / 假时钟，
不会发起真实网络请求，也不会真正弹出系统通知。
"""
from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace

from wsgr_bot.notify import (
    Notifier,
    _NoRedirectHandler,
    mask_url,
    validate_webhook_url,
)

WEBHOOK = "https://api.day.app/secret123?token=abc"
WEBHOOK_MASKED = "https://api.day.app/***"
MACOS_SCRIPT = (
    "on run argv\n"
    "  display notification (item 2 of argv) with title (item 1 of argv)\n"
    "end run"
)


class FakeLogger:
    def __init__(self):
        self.records = []
        self.error_event = threading.Event()

    def _add(self, level, message, args):
        rendered = message % args if args else message
        self.records.append((level, rendered))
        if level == "error":
            self.error_event.set()

    def error(self, message, *args):
        self._add("error", message, args)

    def warning(self, message, *args):
        self._add("warning", message, args)

    def info(self, message, *args):
        self._add("info", message, args)

    def text(self):
        return "\n".join(rendered for _, rendered in self.records)

    def errors(self):
        return [rendered for level, rendered in self.records if level == "error"]


class FakeRunner:
    def __init__(self, returncode=0, exc=None, on_call=None):
        self.returncode = returncode
        self.exc = exc
        self.on_call = on_call
        self.calls = []

    def __call__(self, argv, timeout=None, **kwargs):
        self.calls.append((argv, timeout, kwargs))
        if self.on_call is not None:
            self.on_call(argv, timeout)
        if self.exc is not None:
            raise self.exc
        return subprocess.CompletedProcess(argv, self.returncode)


class FakeResponse:
    def __init__(self, status=200, code=None):
        self.status = status
        if code is not None:
            self.code = code
        self.closed = False

    def close(self):
        self.closed = True


class FakeOpener:
    def __init__(self, response=None, exc=None, on_open=None):
        self.response = response
        self.exc = exc
        self.on_open = on_open
        self.calls = []

    def open(self, request, timeout=None):
        self.calls.append((request, timeout))
        if self.on_open is not None:
            self.on_open(request, timeout)
        if self.exc is not None:
            raise self.exc
        if self.response is not None:
            return self.response
        return FakeResponse()


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _make_notifier(
    *,
    macos_enabled=True,
    webhook_url="",
    cooldown_sec=1800.0,
    timeout_sec=5.0,
    runner=None,
    opener=None,
    clock=None,
    logger=None,
):
    logger = logger if logger is not None else FakeLogger()
    runner = runner if runner is not None else FakeRunner()
    opener = opener if opener is not None else FakeOpener()
    clock = clock if clock is not None else FakeClock()
    notifier = Notifier(
        macos_enabled=macos_enabled,
        webhook_url=webhook_url,
        cooldown_sec=cooldown_sec,
        timeout_sec=timeout_sec,
        logger=logger,
        runner=runner,
        opener=opener,
        clock=clock,
    )
    return notifier, runner, opener, logger, clock


class ValidateWebhookUrlTests(unittest.TestCase):
    def test_empty_or_whitespace_is_disabled(self):
        for value in ("", " ", "\t", "\n", "  \r\n\t "):
            with self.subTest(value=value):
                self.assertEqual(validate_webhook_url(value), (True, ""))

    def test_valid_http_and_https_urls(self):
        urls = (
            "https://api.day.app/secret123?a=1",
            "http://example.com/hook",
            "HTTP://EXAMPLE.COM/hook",
            "https://example.com",
            "https://example.com:8443/path",
            "http://127.0.0.1:8080/hook",
            "http://[::1]:8080/hook",
            "http://localhost:3000/hook",
            "https://user:pass@api.day.app/hook",
            "https://例子.测试/path",
            "https://example.com./path",
            "https://example.com/hook#fragment",
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(validate_webhook_url(url), (True, ""))

    def test_surrounding_whitespace_is_stripped(self):
        self.assertEqual(
            validate_webhook_url("  https://api.day.app/hook \n"), (True, ""))

    def test_non_http_schemes_rejected(self):
        for url in (
            "ftp://api.day.app/hook",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "ws://api.day.app/hook",
            "mailto:user@example.com",
            "api.day.app/hook",
            "//api.day.app/hook",
        ):
            with self.subTest(url=url):
                ok, reason = validate_webhook_url(url)
                self.assertFalse(ok)
                self.assertIsInstance(reason, str)
                self.assertTrue(reason)

    def test_missing_hostname_rejected(self):
        for url in ("http://", "https://", "https:///path", "http://:8080/path"):
            with self.subTest(url=url):
                ok, reason = validate_webhook_url(url)
                self.assertFalse(ok)
                self.assertTrue(reason)

    def test_whitespace_and_control_characters_rejected(self):
        for url in (
            "https://api.day.app/a b",
            "https://api.day.app/a\tb",
            "https://api.day.app/a\nb",
            "https://api.day.app/a\rb",
            "https://api.day.app/a\x00b",
            "https://api.day.app/a\x1fb",
            "https://api.day.app/a\x7fb",
            "https://api.day.app/a\x85b",
            "https://api.day.app/a\u200bb",
            "https://api.day.app/a\u2028b",
            "https://api.day.app/\u3000hook",
        ):
            with self.subTest(url=url):
                ok, reason = validate_webhook_url(url)
                self.assertFalse(ok)
                self.assertTrue(reason)

    def test_invalid_hostnames_rejected(self):
        long_label = "a" * 64
        for url in (
            "https://exa_mple.com/hook",
            "https://-bad.example/hook",
            "https://bad-.example/hook",
            "https://a..b/hook",
            "https://./hook",
            f"https://{long_label}.example/hook",
            "http://256.1.1.1/hook",
            "http://999.999.999.999/hook",
            "http://[gggg::1]/hook",
            "http://[::1/hook",
        ):
            with self.subTest(url=url):
                ok, reason = validate_webhook_url(url)
                self.assertFalse(ok)
                self.assertTrue(reason)

    def test_invalid_ports_rejected(self):
        for url in (
            "http://example.com:abc/hook",
            "http://example.com:99999/hook",
            "http://example.com:-1/hook",
            "http://example.com:80:90/hook",
        ):
            with self.subTest(url=url):
                ok, reason = validate_webhook_url(url)
                self.assertFalse(ok)
                self.assertTrue(reason)

    def test_non_string_values_do_not_raise(self):
        ok, reason = validate_webhook_url(123)
        self.assertFalse(ok)
        self.assertTrue(reason)
        self.assertEqual(validate_webhook_url(None), (True, ""))


class MaskUrlTests(unittest.TestCase):
    def test_path_and_query_are_hidden(self):
        self.assertEqual(
            mask_url("https://api.day.app/secret123?a=1"),
            "https://api.day.app/***",
        )

    def test_empty_values(self):
        for value in ("", "   ", "\n\t"):
            with self.subTest(value=value):
                self.assertEqual(mask_url(value), "")

    def test_hides_path_query_fragment_and_credentials(self):
        url = "https://user:pass@api.day.app:8443/secret123/a?token=abc&x=1#frag"
        masked = mask_url(url)
        self.assertEqual(masked, "https://api.day.app:8443/***")
        for secret in ("user", "pass", "secret123", "token", "abc", "frag"):
            self.assertNotIn(secret, masked)

    def test_bare_host_still_masked(self):
        self.assertEqual(mask_url("https://api.day.app"), "https://api.day.app/***")

    def test_ipv6_host_and_port_preserved(self):
        self.assertEqual(
            mask_url("http://[::1]:8080/secret123?token=abc"),
            "http://[::1]:8080/***",
        )

    def test_scheme_and_host_are_normalized_and_whitespace_trimmed(self):
        self.assertEqual(
            mask_url("  HTTPS://API.DAY.APP/Secret123  "),
            "https://api.day.app/***",
        )

    def test_invalid_urls_never_leak_secrets(self):
        invalid_urls = (
            "ftp://api.day.app/secret123?token=abc",
            "api.day.app/secret123?token=abc",
            "not a url secret123",
            "https://api.day.app/secret123\nnext",
            "https://api.day.app:bad/secret123",
            "http://[::1/secret123",
            "https:///secret123",
        )
        for url in invalid_urls:
            with self.subTest(url=url):
                masked = mask_url(url)
                self.assertNotIn("secret123", masked)
                self.assertNotIn("token=abc", masked)

    def test_non_string_returns_empty(self):
        self.assertEqual(mask_url(None), "")
        self.assertEqual(mask_url(123), "")


class RedirectHandlerTests(unittest.TestCase):
    def _request(self):
        return urllib.request.Request(
            WEBHOOK, data=b"{}", headers={"Content-Type": "application/json"},
            method="POST")

    def test_redirect_request_raises_http_error(self):
        handler = _NoRedirectHandler()
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            handler.redirect_request(
                self._request(), None, 302, "Found",
                {"Location": "https://evil.example/"}, "https://evil.example/")
        self.assertEqual(ctx.exception.code, 302)
        self.assertIn("禁止", str(ctx.exception))
        ctx.exception.close()

    def test_all_3xx_error_handlers_reject_redirect(self):
        handler = _NoRedirectHandler()
        cases = (
            ("http_error_301", 301),
            ("http_error_302", 302),
            ("http_error_303", 303),
            ("http_error_307", 307),
            ("http_error_308", 308),
        )
        for method_name, code in cases:
            with self.subTest(method=method_name):
                method = getattr(handler, method_name)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    method(self._request(), None, code, "Redirect", {})
                self.assertEqual(ctx.exception.code, code)
                ctx.exception.close()

    def test_default_opener_uses_no_redirect_handler(self):
        notifier = Notifier(
            macos_enabled=False, webhook_url=WEBHOOK, logger=FakeLogger())
        handlers = notifier._opener.handlers
        our_handlers = [h for h in handlers if type(h) is _NoRedirectHandler]
        self.assertEqual(len(our_handlers), 1)
        self.assertFalse(
            any(type(h) is urllib.request.HTTPRedirectHandler for h in handlers))


class MacOSChannelTests(unittest.TestCase):
    def test_exact_argv_and_timeout(self):
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(
            timeout_sec=2.5, runner=runner)
        self.assertTrue(notifier.notify("标题", "内容", sync=True))
        self.assertEqual(len(runner.calls), 1)
        argv, timeout, kwargs = runner.calls[0]
        self.assertEqual(
            argv,
            ["/usr/bin/osascript", "-e", MACOS_SCRIPT, "--", "标题", "内容"],
        )
        self.assertEqual(timeout, 2.5)
        self.assertNotIn("shell", kwargs)

    def test_quotes_and_newlines_are_safe_argv_items(self):
        title = '标题 "double" \'single\' `backtick` $(rm -rf /)'
        message = '第一行\n第二行 "quoted" $(touch /tmp/pwned); `id` \\n'
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(runner=runner)
        self.assertTrue(notifier.notify(title, message, sync=True))
        argv = runner.calls[0][0]
        self.assertEqual(len(argv), 6)
        self.assertEqual(argv[0], "/usr/bin/osascript")
        self.assertEqual(argv[1], "-e")
        self.assertEqual(argv[2], MACOS_SCRIPT)
        self.assertEqual(argv[3], "--")
        self.assertEqual(argv[4], title)
        self.assertEqual(argv[5], message)
        self.assertNotIn(title, argv[2])
        self.assertNotIn(message, argv[2])

    def test_nonzero_exit_code_is_failure_and_logged(self):
        logger = FakeLogger()
        notifier, _, _, _, _ = _make_notifier(
            runner=FakeRunner(returncode=1), logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        self.assertIn("退出码 1", logger.text())

    def test_runner_exception_is_caught_and_logged(self):
        logger = FakeLogger()
        runner = FakeRunner(exc=RuntimeError("osascript exploded"))
        notifier, _, _, _, _ = _make_notifier(runner=runner, logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        self.assertTrue(logger.errors())
        self.assertIn("RuntimeError", logger.text())
        self.assertIn("osascript exploded", logger.text())

    def test_timeout_exception_is_caught_and_logged(self):
        logger = FakeLogger()
        exc = subprocess.TimeoutExpired(["osascript"], 0.01)
        notifier, _, _, _, _ = _make_notifier(
            runner=FakeRunner(exc=exc), logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        self.assertIn("TimeoutExpired", logger.text())

    def test_default_runner_is_subprocess_run(self):
        notifier = Notifier(
            macos_enabled=False, webhook_url="", logger=FakeLogger())
        self.assertIs(notifier._runner, subprocess.run)

    def test_integer_runner_result_is_treated_as_exit_code(self):
        for code, expected in ((0, True), (1, False)):
            with self.subTest(code=code):
                logger = FakeLogger()
                notifier = Notifier(
                    macos_enabled=True, webhook_url="", logger=logger,
                    runner=lambda argv, timeout=None, c=code: c)
                self.assertIs(notifier.notify("t", "m", sync=True), expected)


class WebhookChannelTests(unittest.TestCase):
    def test_post_json_payload_headers_and_timeout(self):
        response = FakeResponse(status=200)
        opener = FakeOpener(response=response)
        runner = FakeRunner()
        notifier, runner, opener, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK, timeout_sec=3.5,
            runner=runner, opener=opener)
        self.assertTrue(
            notifier.notify("标题", "内容", level="warning", sync=True))
        self.assertEqual(runner.calls, [])
        self.assertEqual(len(opener.calls), 1)
        request, timeout = opener.calls[0]
        self.assertEqual(timeout, 3.5)
        self.assertEqual(request.full_url, WEBHOOK)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            request.get_header("Content-type"),
            "application/json; charset=utf-8",
        )
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(
            payload,
            {
                "title": "标题",
                "body": "内容",
                "text": "标题: 内容",
                "content": "内容",
                "level": "warning",
            },
        )
        self.assertTrue(response.closed)

    def test_default_response_status_is_success(self):
        opener = FakeOpener()  # 默认返回状态码 200 的假响应
        notifier, _, opener, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK, opener=opener)
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertEqual(len(opener.calls), 1)

    def test_webhook_url_is_trimmed_before_request(self):
        opener = FakeOpener()
        notifier, _, opener, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=f"  {WEBHOOK}  ", opener=opener)
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertEqual(opener.calls[0][0].full_url, WEBHOOK)

    def test_redirect_error_is_caught_and_masked(self):
        logger = FakeLogger()
        exc = urllib.error.HTTPError(
            WEBHOOK, 302, "Found", {"Location": "https://evil.example/"}, None)
        opener = FakeOpener(exc=exc)
        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK, opener=opener,
            logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        log = logger.text()
        self.assertIn("Webhook", log)
        self.assertIn(WEBHOOK_MASKED, log)
        self.assertNotIn("secret123", log)
        self.assertNotIn("token=abc", log)
        self.assertNotIn("evil.example", log)
        exc.close()

    def test_exception_with_raw_url_is_masked(self):
        logger = FakeLogger()
        opener = FakeOpener(exc=RuntimeError(f"POST {WEBHOOK} failed"))
        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK, opener=opener,
            logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        log = logger.text()
        self.assertIn(WEBHOOK_MASKED, log)
        self.assertNotIn("secret123", log)
        self.assertNotIn("token=abc", log)

    def test_exception_with_path_and_query_only_is_masked(self):
        logger = FakeLogger()
        opener = FakeOpener(
            exc=RuntimeError("failed at /secret123 with token=abc"))
        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK, opener=opener,
            logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        log = logger.text()
        self.assertNotIn("secret123", log)
        self.assertNotIn("token=abc", log)
        self.assertIn("RuntimeError", log)

    def test_non_2xx_status_is_failure_and_response_closed(self):
        logger = FakeLogger()
        response = FakeResponse(status=503)
        opener = FakeOpener(response=response)
        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK, opener=opener,
            logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        self.assertTrue(response.closed)
        self.assertIn("HTTP 503", logger.text())
        self.assertNotIn("secret123", logger.text())

    def test_non_2xx_code_attribute_is_failure(self):
        logger = FakeLogger()
        response = FakeResponse(status=None, code=302)
        opener = FakeOpener(response=response)
        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK, opener=opener,
            logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        self.assertTrue(response.closed)
        self.assertIn("HTTP 302", logger.text())

    def test_non_2xx_status_code_attribute_is_failure(self):
        logger = FakeLogger()

        class Response:
            status_code = 500

        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK,
            opener=FakeOpener(response=Response()), logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        self.assertIn("HTTP 500", logger.text())

    def test_callable_opener_is_supported(self):
        calls = []

        def opener(request, timeout=None):
            calls.append((request, timeout))
            return SimpleNamespace(status=200)

        notifier = Notifier(
            macos_enabled=False, webhook_url=WEBHOOK, logger=FakeLogger(),
            opener=opener)
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0].full_url, WEBHOOK)
        self.assertEqual(calls[0][1], 5.0)

    def test_network_timeout_is_caught(self):
        logger = FakeLogger()
        opener = FakeOpener(exc=TimeoutError("timed out"))
        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK, opener=opener,
            logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        self.assertIn("TimeoutError", logger.text())
        self.assertNotIn("secret123", logger.text())

    def test_invalid_webhook_is_ignored_and_logged_masked(self):
        logger = FakeLogger()
        opener = FakeOpener()
        runner = FakeRunner()
        bad_url = "ftp://api.day.app/secret123?token=abc"
        notifier, runner, opener, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=bad_url, opener=opener,
            runner=runner, logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        self.assertEqual(runner.calls, [])
        self.assertEqual(opener.calls, [])
        log = logger.text()
        self.assertIn("无效", log)
        self.assertNotIn("secret123", log)
        self.assertNotIn("token=abc", log)

    def test_empty_webhook_is_silently_disabled(self):
        logger = FakeLogger()
        opener = FakeOpener()
        notifier, _, opener, _, _ = _make_notifier(
            macos_enabled=False, webhook_url="", opener=opener, logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        self.assertEqual(opener.calls, [])
        self.assertEqual(logger.records, [])


class DedupTests(unittest.TestCase):
    def test_second_call_within_cooldown_is_skipped(self):
        clock = FakeClock(100.0)
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(
            cooldown_sec=1800.0, runner=runner, clock=clock)
        self.assertTrue(notifier.notify("t1", "m1", dedup_key="k", sync=True))
        clock.advance(100.0)
        self.assertFalse(notifier.notify("t2", "m2", dedup_key="k", sync=True))
        self.assertEqual(len(runner.calls), 1)
        clock.advance(1699.9)
        self.assertFalse(notifier.notify("t3", "m3", dedup_key="k", sync=True))
        self.assertEqual(len(runner.calls), 1)
        clock.advance(0.1)  # 恰好达到冷却时间，允许再次发送
        self.assertTrue(notifier.notify("t4", "m4", dedup_key="k", sync=True))
        self.assertEqual(len(runner.calls), 2)

    def test_per_call_cooldown_overrides_default(self):
        clock = FakeClock(10.0)
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(
            cooldown_sec=1800.0, runner=runner, clock=clock)
        self.assertTrue(notifier.notify(
            "t", "m", dedup_key="k", cooldown_sec=5.0, sync=True))
        clock.advance(4.9)
        self.assertFalse(notifier.notify(
            "t", "m", dedup_key="k", cooldown_sec=5.0, sync=True))
        clock.advance(0.2)
        self.assertTrue(notifier.notify(
            "t", "m", dedup_key="k", cooldown_sec=5.0, sync=True))
        self.assertEqual(len(runner.calls), 2)

    def test_zero_cooldown_never_skips(self):
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(
            cooldown_sec=0.0, runner=runner)
        self.assertTrue(notifier.notify("t", "m", dedup_key="k", sync=True))
        self.assertTrue(notifier.notify("t", "m", dedup_key="k", sync=True))
        self.assertEqual(len(runner.calls), 2)

    def test_distinct_keys_are_independent(self):
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(runner=runner)
        self.assertTrue(notifier.notify("t", "m", dedup_key="a", sync=True))
        self.assertTrue(notifier.notify("t", "m", dedup_key="b", sync=True))
        self.assertFalse(notifier.notify("t", "m", dedup_key="a", sync=True))
        self.assertFalse(notifier.notify("t", "m", dedup_key="b", sync=True))
        self.assertEqual(len(runner.calls), 2)

    def test_missing_or_empty_dedup_key_never_skips(self):
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(runner=runner)
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertTrue(notifier.notify("t", "m", dedup_key="", sync=True))
        self.assertTrue(notifier.notify("t", "m", dedup_key="", sync=True))
        self.assertEqual(len(runner.calls), 4)

    def test_clear_dedup_all(self):
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(runner=runner)
        self.assertTrue(notifier.notify("t", "m", dedup_key="a", sync=True))
        self.assertTrue(notifier.notify("t", "m", dedup_key="b", sync=True))
        notifier.clear_dedup()
        self.assertTrue(notifier.notify("t", "m", dedup_key="a", sync=True))
        self.assertTrue(notifier.notify("t", "m", dedup_key="b", sync=True))
        self.assertEqual(len(runner.calls), 4)

    def test_clear_dedup_prefix(self):
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(runner=runner)
        for key in ("job:1", "job:2", "other:1"):
            self.assertTrue(notifier.notify("t", "m", dedup_key=key, sync=True))
        notifier.clear_dedup("job:")
        self.assertTrue(notifier.notify("t", "m", dedup_key="job:1", sync=True))
        self.assertTrue(notifier.notify("t", "m", dedup_key="job:2", sync=True))
        self.assertFalse(notifier.notify("t", "m", dedup_key="other:1", sync=True))
        self.assertEqual(len(runner.calls), 5)

    def test_clear_dedup_empty_prefix_clears_all(self):
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(runner=runner)
        self.assertTrue(notifier.notify("t", "m", dedup_key="a", sync=True))
        notifier.clear_dedup("")
        self.assertTrue(notifier.notify("t", "m", dedup_key="a", sync=True))
        self.assertEqual(len(runner.calls), 2)

    def test_no_channel_does_not_consume_dedup(self):
        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=False, webhook_url="", logger=FakeLogger())
        self.assertFalse(notifier.notify("t", "m", dedup_key="k", sync=True))
        self.assertEqual(notifier._last_sent, {})


class ChannelSelectionTests(unittest.TestCase):
    def test_no_channels_returns_false_without_calls(self):
        runner = FakeRunner()
        opener = FakeOpener()
        logger = FakeLogger()
        notifier, runner, opener, logger, _ = _make_notifier(
            macos_enabled=False, webhook_url="", runner=runner, opener=opener,
            logger=logger)
        self.assertFalse(notifier.notify("t", "m", sync=True))
        self.assertFalse(notifier.notify("t", "m", sync=False))
        self.assertEqual(runner.calls, [])
        self.assertEqual(opener.calls, [])
        self.assertEqual(logger.records, [])

    def test_macos_only_when_webhook_empty(self):
        notifier, runner, opener, _, _ = _make_notifier(
            macos_enabled=True, webhook_url="")
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(opener.calls, [])

    def test_webhook_only_when_macos_disabled(self):
        notifier, runner, opener, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK)
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertEqual(runner.calls, [])
        self.assertEqual(len(opener.calls), 1)

    def test_both_channels_send(self):
        notifier, runner, opener, _, _ = _make_notifier(
            macos_enabled=True, webhook_url=WEBHOOK)
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(len(opener.calls), 1)

    def test_one_channel_failure_does_not_block_other(self):
        logger = FakeLogger()
        notifier, _, opener, _, _ = _make_notifier(
            macos_enabled=True, webhook_url=WEBHOOK,
            runner=FakeRunner(exc=RuntimeError("mac failed")), opener=FakeOpener(),
            logger=logger)
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertEqual(len(opener.calls), 1)
        self.assertIn("mac failed", logger.text())

    def test_webhook_failure_does_not_block_macos(self):
        logger = FakeLogger()
        notifier, runner, _, _, _ = _make_notifier(
            macos_enabled=True, webhook_url=WEBHOOK, runner=FakeRunner(),
            opener=FakeOpener(exc=RuntimeError("webhook failed")), logger=logger)
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertEqual(len(runner.calls), 1)
        self.assertTrue(logger.errors())


class AsyncNotifyTests(unittest.TestCase):
    def test_async_returns_immediately_on_daemon_thread(self):
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        seen = {}

        def runner(argv, timeout=None):
            seen["thread"] = threading.current_thread()
            seen["argv"] = argv
            started.set()
            if not release.wait(2.0):
                raise RuntimeError("测试未及时释放异步线程")
            finished.set()
            return SimpleNamespace(returncode=0)

        notifier, _, _, _, _ = _make_notifier(runner=runner)
        started_at = time.monotonic()
        result = notifier.notify("标题", "内容", sync=False)
        elapsed = time.monotonic() - started_at
        try:
            self.assertTrue(result)
            self.assertLess(elapsed, 0.5)
            self.assertTrue(started.wait(2.0))
            worker = seen["thread"]
            self.assertIsNot(worker, threading.current_thread())
            self.assertTrue(worker.daemon)
            self.assertEqual(
                seen["argv"],
                ["/usr/bin/osascript", "-e", MACOS_SCRIPT, "--", "标题", "内容"],
            )
            self.assertFalse(finished.is_set())
        finally:
            release.set()
        self.assertTrue(finished.wait(2.0))
        worker.join(2.0)
        self.assertFalse(worker.is_alive())

    def test_async_exception_is_caught_and_logged(self):
        seen = {}

        def runner(argv, timeout=None):
            seen["thread"] = threading.current_thread()
            raise RuntimeError("async boom")

        logger = FakeLogger()
        notifier, _, _, _, _ = _make_notifier(runner=runner, logger=logger)
        self.assertTrue(notifier.notify("t", "m", sync=False))
        self.assertTrue(logger.error_event.wait(2.0))
        seen["thread"].join(2.0)
        self.assertFalse(seen["thread"].is_alive())
        self.assertIn("RuntimeError", logger.text())
        self.assertIn("async boom", logger.text())

    def test_async_webhook_failure_masks_url(self):
        opened = threading.Event()
        seen = {}

        def on_open(request, timeout):
            seen["thread"] = threading.current_thread()
            opened.set()

        logger = FakeLogger()
        opener = FakeOpener(
            exc=RuntimeError(f"POST {WEBHOOK} failed"), on_open=on_open)
        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK, opener=opener,
            logger=logger)
        self.assertTrue(notifier.notify("t", "m", sync=False))
        self.assertTrue(opened.wait(2.0))
        self.assertTrue(logger.error_event.wait(2.0))
        seen["thread"].join(2.0)
        log = logger.text()
        self.assertIn(WEBHOOK_MASKED, log)
        self.assertNotIn("secret123", log)
        self.assertNotIn("token=abc", log)

    def test_async_dedup_blocks_repeat_before_first_finishes(self):
        started = threading.Event()
        release = threading.Event()
        seen = {}
        calls = []

        def runner(argv, timeout=None):
            seen["thread"] = threading.current_thread()
            calls.append(argv)
            started.set()
            release.wait(2.0)
            return SimpleNamespace(returncode=0)

        notifier, _, _, _, _ = _make_notifier(runner=runner)
        try:
            self.assertTrue(notifier.notify(
                "t", "m", dedup_key="k", sync=False))
            self.assertTrue(started.wait(2.0))
            self.assertFalse(notifier.notify(
                "t", "m", dedup_key="k", sync=False))
            self.assertEqual(len(calls), 1)
        finally:
            release.set()
        seen["thread"].join(2.0)
        self.assertFalse(seen["thread"].is_alive())

    def test_thread_start_failure_returns_false_and_logs(self):
        logger = FakeLogger()
        notifier, _, _, _, _ = _make_notifier(logger=logger)
        original = threading.Thread

        class BrokenThread:
            def __init__(self, *args, **kwargs):
                raise RuntimeError("cannot start thread")

        threading.Thread = BrokenThread
        try:
            self.assertFalse(notifier.notify("t", "m", sync=False))
        finally:
            threading.Thread = original
        self.assertIn("cannot start thread", logger.text())


class SendTestTests(unittest.TestCase):
    def test_both_channels_success_and_webhook_masked(self):
        runner = FakeRunner()
        opener = FakeOpener()
        notifier, runner, opener, _, _ = _make_notifier(
            macos_enabled=True, webhook_url=WEBHOOK, runner=runner,
            opener=opener)
        ok, summary = notifier.send_test()
        self.assertTrue(ok)
        self.assertIsInstance(summary, str)
        self.assertIn("成功", summary)
        self.assertIn("macOS", summary)
        self.assertIn(WEBHOOK_MASKED, summary)
        self.assertNotIn("secret123", summary)
        self.assertNotIn("token=abc", summary)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(len(opener.calls), 1)

    def test_webhook_only_success(self):
        notifier, runner, opener, _, _ = _make_notifier(
            macos_enabled=False, webhook_url=WEBHOOK)
        ok, summary = notifier.send_test()
        self.assertTrue(ok)
        self.assertIn("Webhook", summary)
        self.assertIn(WEBHOOK_MASKED, summary)
        self.assertNotIn("macOS", summary)
        self.assertEqual(runner.calls, [])
        self.assertEqual(len(opener.calls), 1)
        self.assertEqual(json.loads(opener.calls[0][0].data)["title"], "远征助手测试通知")

    def test_macos_only_success(self):
        notifier, runner, opener, _, _ = _make_notifier(
            macos_enabled=True, webhook_url="")
        ok, summary = notifier.send_test()
        self.assertTrue(ok)
        self.assertIn("macOS", summary)
        self.assertNotIn("Webhook", summary)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(opener.calls, [])

    def test_all_channels_failure(self):
        logger = FakeLogger()
        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=True, webhook_url=WEBHOOK,
            runner=FakeRunner(exc=RuntimeError("mac down")),
            opener=FakeOpener(exc=RuntimeError(f"webhook down {WEBHOOK}")),
            logger=logger)
        ok, summary = notifier.send_test()
        self.assertFalse(ok)
        self.assertIn("失败", summary)
        self.assertIn(WEBHOOK_MASKED, summary)
        self.assertNotIn("secret123", summary)
        self.assertNotIn("token=abc", summary)
        self.assertEqual(len(logger.errors()), 2)

    def test_partial_failure_is_reported_as_success(self):
        logger = FakeLogger()
        notifier, _, _, _, _ = _make_notifier(
            macos_enabled=True, webhook_url=WEBHOOK,
            runner=FakeRunner(exc=RuntimeError("mac down")),
            opener=FakeOpener(), logger=logger)
        ok, summary = notifier.send_test()
        self.assertTrue(ok)
        self.assertIn("macOS 通知：失败", summary)
        self.assertIn("Webhook 通知", summary)
        self.assertIn("成功", summary)
        self.assertIn(WEBHOOK_MASKED, summary)
        self.assertEqual(len(logger.errors()), 1)

    def test_no_channels_enabled(self):
        notifier, runner, opener, _, _ = _make_notifier(
            macos_enabled=False, webhook_url="")
        ok, summary = notifier.send_test()
        self.assertFalse(ok)
        self.assertIn("未启用", summary)
        self.assertEqual(runner.calls, [])
        self.assertEqual(opener.calls, [])

    def test_invalid_webhook_only_is_not_sent(self):
        logger = FakeLogger()
        opener = FakeOpener()
        runner = FakeRunner()
        bad_url = "ftp://api.day.app/secret123?token=abc"
        notifier = Notifier(
            macos_enabled=False, webhook_url=bad_url, logger=logger,
            runner=runner, opener=opener)
        ok, summary = notifier.send_test()
        self.assertFalse(ok)
        self.assertIn("无效", summary)
        self.assertNotIn("secret123", summary)
        self.assertNotIn("token=abc", summary)
        self.assertEqual(opener.calls, [])
        self.assertEqual(runner.calls, [])

    def test_send_test_bypasses_dedup_and_keeps_it(self):
        runner = FakeRunner()
        opener = FakeOpener()
        clock = FakeClock(50.0)
        notifier, runner, opener, _, _ = _make_notifier(
            macos_enabled=True, webhook_url=WEBHOOK, runner=runner,
            opener=opener, clock=clock)
        self.assertTrue(notifier.notify("t", "m", dedup_key="k", sync=True))
        self.assertEqual(len(runner.calls), 1)
        ok, _ = notifier.send_test()
        self.assertTrue(ok)
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(len(opener.calls), 2)
        # send_test 不走 dedup，也不会清除或重置已有去重记录
        self.assertFalse(notifier.notify("t", "m", dedup_key="k", sync=True))
        self.assertEqual(len(runner.calls), 2)

    def test_send_test_does_not_create_dedup_record(self):
        runner = FakeRunner()
        notifier, runner, _, _, _ = _make_notifier(
            macos_enabled=True, webhook_url="", runner=runner)
        ok, _ = notifier.send_test()
        self.assertTrue(ok)
        self.assertEqual(len(runner.calls), 1)
        self.assertTrue(notifier.notify("t", "m", dedup_key="k", sync=True))
        self.assertFalse(notifier.notify("t", "m", dedup_key="k", sync=True))
        self.assertEqual(len(runner.calls), 2)

    def test_unexpected_internal_error_is_caught(self):
        logger = FakeLogger()
        notifier, _, _, _, _ = _make_notifier(logger=logger)

        def broken():
            raise RuntimeError("unexpected test notify failure")

        notifier._send_test = broken
        ok, summary = notifier.send_test()
        self.assertFalse(ok)
        self.assertIn("失败", summary)
        self.assertIn("unexpected test notify failure", logger.text())


class FromConfigTests(unittest.TestCase):
    def test_empty_config_uses_defaults(self):
        for cfg in ({}, {"notifications": None}, {"notifications": {}}):
            with self.subTest(cfg=cfg):
                logger = FakeLogger()
                notifier = Notifier.from_config(cfg, logger=logger)
                self.assertTrue(notifier._macos_enabled)
                self.assertEqual(notifier._webhook_url, "")
                self.assertEqual(notifier._cooldown_sec, 1800.0)
                self.assertEqual(notifier._timeout_sec, 5.0)
                self.assertIs(notifier._logger, logger)

    def test_reads_notification_settings(self):
        cfg = {
            "notifications": {
                "macos_enabled": False,
                "webhook_url": WEBHOOK,
                "cooldown_sec": 42.5,
            }
        }
        logger = FakeLogger()
        notifier = Notifier.from_config(cfg, logger=logger)
        self.assertFalse(notifier._macos_enabled)
        self.assertEqual(notifier._webhook_url, WEBHOOK)
        self.assertEqual(notifier._cooldown_sec, 42.5)
        self.assertIs(notifier._logger, logger)
        self.assertTrue(notifier._webhook_valid)
        self.assertFalse(notifier.macos_enabled)
        self.assertEqual(notifier.webhook_url, WEBHOOK)
        self.assertEqual(notifier.cooldown_sec, 42.5)
        self.assertEqual(notifier.timeout_sec, 5.0)

    def test_zero_cooldown_is_preserved(self):
        notifier = Notifier.from_config(
            {"notifications": {"cooldown_sec": 0}}, logger=FakeLogger())
        self.assertEqual(notifier._cooldown_sec, 0.0)

    def test_false_string_macos_disabled(self):
        notifier = Notifier.from_config(
            {"notifications": {"macos_enabled": "false"}}, logger=FakeLogger())
        self.assertFalse(notifier._macos_enabled)

    def test_invalid_cooldown_falls_back_to_default(self):
        for value in ("abc", -5, None, float("inf"), True):
            with self.subTest(value=value):
                notifier = Notifier.from_config(
                    {"notifications": {"cooldown_sec": value}},
                    logger=FakeLogger())
                self.assertEqual(notifier._cooldown_sec, 1800.0)

    def test_webhook_none_is_treated_as_empty(self):
        notifier = Notifier.from_config(
            {"notifications": {"webhook_url": None}})
        self.assertEqual(notifier._webhook_url, "")
        self.assertFalse(notifier._webhook_valid)
        self.assertIsInstance(notifier._logger, logging.Logger)

    def test_uses_default_logger_when_not_provided(self):
        notifier = Notifier.from_config({})
        self.assertIsNotNone(notifier._logger)

    def test_non_dict_root_and_section_are_ignored(self):
        notifier = Notifier.from_config(None, logger=FakeLogger())
        self.assertTrue(notifier._macos_enabled)
        self.assertEqual(notifier._webhook_url, "")
        notifier = Notifier.from_config(
            {"notifications": "invalid"}, logger=FakeLogger())
        self.assertTrue(notifier._macos_enabled)
        self.assertEqual(notifier._webhook_url, "")


class ConstructorDefaultsTests(unittest.TestCase):
    def test_defaults(self):
        notifier = Notifier(logger=FakeLogger())
        self.assertTrue(notifier._macos_enabled)
        self.assertEqual(notifier._webhook_url, "")
        self.assertEqual(notifier._cooldown_sec, 1800.0)
        self.assertEqual(notifier._timeout_sec, 5.0)
        self.assertIs(notifier._runner, subprocess.run)
        self.assertIs(notifier._clock, time.monotonic)
        self.assertIsNotNone(notifier._logger)
        handlers = notifier._opener.handlers
        self.assertTrue(any(type(h) is _NoRedirectHandler for h in handlers))

    def test_injected_dependencies_are_used(self):
        runner = FakeRunner()
        opener = FakeOpener()
        clock = FakeClock()
        logger = FakeLogger()
        notifier = Notifier(
            macos_enabled=True,
            webhook_url=WEBHOOK,
            cooldown_sec=0.0,
            timeout_sec=1.5,
            logger=logger,
            runner=runner,
            opener=opener,
            clock=clock,
        )
        self.assertIs(notifier._runner, runner)
        self.assertIs(notifier._opener, opener)
        self.assertIs(notifier._clock, clock)
        self.assertIs(notifier._logger, logger)
        self.assertTrue(notifier.notify("t", "m", sync=True))
        self.assertEqual(runner.calls[0][1], 1.5)
        self.assertEqual(opener.calls[0][1], 1.5)


if __name__ == "__main__":
    unittest.main()
