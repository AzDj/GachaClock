import os
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest import mock

import run_spider
from run_spider import (
    RETRY_FLAG_ENV,
    build_retry_env,
    ensure_spiders_produced_items,
    parse_allow_empty,
    partition_spider_output,
    resolve_retry_groups,
    warn_tolerated,
)


class FakeStats:
    def __init__(self, item_count):
        self.item_count = item_count

    def get_value(self, key, default=None):
        if key == "item_scraped_count":
            return self.item_count
        return default


class FakeCrawler:
    def __init__(self, item_count):
        self.stats = FakeStats(item_count)


class SpiderOutputValidationTest(unittest.TestCase):
    def test_all_spiders_produced_items(self):
        ensure_spiders_produced_items(
            [("zzz", FakeCrawler(4)), ("zzz-history", FakeCrawler(36))]
        )

    def test_empty_spider_fails_explicitly(self):
        with self.assertRaisesRegex(RuntimeError, "zzz"):
            ensure_spiders_produced_items(
                [("zzz", FakeCrawler(0)), ("zzz-history", FakeCrawler(36))]
            )

    def test_allow_empty_tolerates_listed_spider(self):
        ensure_spiders_produced_items(
            [("zzz", FakeCrawler(4)), ("endfield/history", FakeCrawler(0))],
            allow_empty={"endfield/history"},
        )

    def test_allow_empty_does_not_cover_other_spiders(self):
        with self.assertRaisesRegex(RuntimeError, "ww"):
            ensure_spiders_produced_items(
                [("ww", FakeCrawler(0)), ("endfield/history", FakeCrawler(0))],
                allow_empty={"endfield/history"},
            )

    def test_parse_allow_empty(self):
        self.assertEqual(parse_allow_empty(" a , b,, "), {"a", "b"})
        self.assertEqual(parse_allow_empty(""), set())
        self.assertEqual(parse_allow_empty(None), set())


class PartitionSpiderOutputTest(unittest.TestCase):
    def test_split_empty_and_tolerated(self):
        empty, tolerated = partition_spider_output(
            [
                ("zzz", FakeCrawler(4)),
                ("ys", FakeCrawler(0)),
                ("endfield/history", FakeCrawler(0)),
            ],
            allow_empty={"endfield/history"},
        )
        self.assertEqual(empty, ["ys"])
        self.assertEqual(tolerated, ["endfield/history"])

    def test_no_empty_spiders(self):
        empty, tolerated = partition_spider_output(
            [("zzz", FakeCrawler(4)), ("ys", FakeCrawler(2))]
        )
        self.assertEqual((empty, tolerated), ([], []))


class ResolveRetryGroupsTest(unittest.TestCase):
    def test_map_spider_names_to_groups(self):
        # 爬虫名与游戏组名不同（如 sr/role 属于 sr 组）。
        self.assertEqual(resolve_retry_groups(["ys"]), ["ys"])
        self.assertEqual(resolve_retry_groups(["sr/role"]), ["sr"])
        self.assertEqual(
            resolve_retry_groups(["ys", "endfield/history"]), ["endfield", "ys"]
        )

    def test_unknown_spider_maps_to_nothing(self):
        self.assertEqual(resolve_retry_groups(["not-a-spider"]), [])

    def test_warn_tolerated_prints_annotation(self):
        import io
        from contextlib import redirect_stdout

        buffer = io.StringIO()
        with redirect_stdout(buffer):
            warn_tolerated(["endfield/history"])
        self.assertIn("::warning::endfield/history", buffer.getvalue())


class RetryGuardTest(unittest.TestCase):
    """空产出只允许重试一次；重试子进程必须读到标记后直接判失败。"""

    def setUp(self):
        self.argv = ["run_spider.py", "--games", "zzz", "--allow-empty", "endfield/history"]
        # 两个爬虫都 0 产出，复现线上 zzz 换池后整组为空的场景。
        self.process = mock.Mock()
        self.process.create_crawler.return_value = FakeCrawler(0)
        self.patches = [
            mock.patch.object(run_spider.sys, "argv", self.argv),
            mock.patch.object(run_spider, "get_project_settings", return_value={}),
            mock.patch.object(run_spider, "CrawlerProcess", return_value=self.process),
            mock.patch.dict(os.environ, {RETRY_FLAG_ENV: ""}, clear=False),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()

    def test_retry_env_carries_guard_flag(self):
        base = {"PATH": "/usr/bin"}
        env = build_retry_env(base)
        self.assertEqual(env[RETRY_FLAG_ENV], "1")
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertEqual(base, {"PATH": "/usr/bin"})

    def test_first_failure_spawns_single_retry_with_flag(self):
        with mock.patch.object(run_spider.subprocess, "call", return_value=1) as call:
            with redirect_stdout(StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    run_spider.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertEqual(call.call_count, 1)
        child_env = call.call_args.kwargs["env"]
        self.assertEqual(child_env[RETRY_FLAG_ENV], "1")
        self.assertNotIn("RETRY_FLAG_ENV", child_env)

    def test_retry_subprocess_never_retries_again(self):
        # 回归：标记生效时不得再派生子进程，否则会无限重试直到 CI 超时。
        os.environ[RETRY_FLAG_ENV] = "1"
        with mock.patch.object(run_spider.subprocess, "call") as call:
            with redirect_stdout(StringIO()):
                with self.assertRaisesRegex(RuntimeError, "zzz"):
                    run_spider.main()
        call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
