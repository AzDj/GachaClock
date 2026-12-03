import json

import pytest
from scrapy.http import HtmlResponse

from spider.spiders.ww_history import WwHistorySpider


def build_flight_html(banners, extra_html=""):
    """把卡池数组包装成 Next.js flight payload 形式的 HTML。"""
    flight_chunk = json.dumps(
        'Foo,"banners":' + json.dumps(banners, ensure_ascii=False, separators=(",", ":")) + ",Bar"
    )
    return (
        "<html><head></head><body><script>"
        f'self.__next_f.push([1,{flight_chunk}])'
        "</script></body></html>" + extra_html
    )


def make_banner(banner_id="wuwa-3.7-1", version="3.7", phase=1, kind=None,
                start_ms=1790737200000, end_ms=1792547940000,
                names=("心", "卜灵"), art_image="https://assets.example/banner.webp",
                hidden=False):
    return {
        "id": banner_id,
        "title": "Version 3.7 Featured Resonator Convene [Phase I]",
        "kind": kind,
        "version": version,
        "phase": phase,
        "startAt": start_ms,
        "endAt": end_ms,
        "characters": [
            {"id": f"c{i}", "enName": n, "zhName": n, "icon": f"/icons/wuwa/characters/{n}.png"}
            for i, n in enumerate(names)
        ],
        "art": {
            "images": [
                {"src": art_image, "label": "cover", "hidden": hidden},
            ],
        } if art_image else "$undefined",
    }


@pytest.fixture
def spider():
    return WwHistorySpider()


def test_parse_extracts_banners_sorted_desc(spider):
    older = make_banner(banner_id="wuwa-1.0-1", version="1.0", start_ms=1716429600000,
                        end_ms=1717639140000, names=("忌炎",))
    newer = make_banner(banner_id="wuwa-3.7-1", version="3.7")
    response = HtmlResponse(spider.source_url, body=build_flight_html([older, newer]), encoding="utf-8")

    items = list(spider.parse(response))

    assert [item["version"] for item in items] == ["3.7上半", "1.0上半"]
    first = items[0]
    assert first["title"] == "角色唤取 3.7上半"
    assert first["type"] == "角色"
    assert first["timer"] == "2026-09-30 11:00:00 ~ 2026-10-21 09:59:00"
    assert first["s"] == ["心", "卜灵"]
    assert first["img"] == "https://assets.example/banner.webp"


def test_parse_special_kinds_get_labels(spider):
    banners = [
        make_banner(banner_id="wuwa-3.5-legacy-3", version="3.5", phase=3, kind="legacy",
                    names=("忌炎", "吟霖"), art_image=None),
        make_banner(banner_id="wuwa-3.4-collab-1", version="3.4", phase=1, kind="collab",
                    names=("露西", "丽贝卡"), art_image=None),
        make_banner(banner_id="wuwa-2.3-anniversary-1", version="2.3", phase=1, kind="anniversary",
                    names=("忌炎",)),
    ]
    response = HtmlResponse(spider.source_url, body=build_flight_html(banners), encoding="utf-8")

    items = list(spider.parse(response))

    assert [item["version"] for item in items] == ["3.5复刻", "3.4联动上半", "2.3周年上半"]
    # 无宣传图时回退到首位角色图标
    assert items[0]["img"] == "https://bannerhistory.app/icons/wuwa/characters/忌炎.png"


def test_parse_dedupes_repeated_payloads(spider):
    banner = make_banner()
    duplicated_html = build_flight_html([banner]) + build_flight_html([banner])
    response = HtmlResponse(spider.source_url, body=duplicated_html, encoding="utf-8")

    items = list(spider.parse(response))

    assert len(items) == 1


def test_parse_skips_invalid_banners(spider):
    incomplete = make_banner(banner_id="wuwa-9.9-1", version="9.9", names=())
    complete = make_banner()
    response = HtmlResponse(spider.source_url, body=build_flight_html([incomplete, complete]), encoding="utf-8")

    items = list(spider.parse(response))

    assert [item["version"] for item in items] == ["3.7上半"]


def test_parse_raises_on_empty_payload(spider):
    response = HtmlResponse(spider.source_url, body="<html><body>no data</body></html>", encoding="utf-8")

    with pytest.raises(ValueError, match="bannerhistory"):
        list(spider.parse(response))


def test_start_request_reports_download_failure(spider):
    """下载失败必须进入 errback，否则 0 产出时日志里没有任何原因。"""
    import asyncio

    async def first_request():
        return await spider.start().__anext__()

    # scrapy 已安装 asyncio reactor，asyncio.run() 会报「事件循环已在运行」。
    loop = asyncio.new_event_loop()
    try:
        request = loop.run_until_complete(first_request())
    finally:
        loop.close()

    assert request.errback == spider.on_download_failed
    # 请求头必须覆盖全局的 Chrome/58 标识，且保留浏览器常见的 Accept 头。
    assert request.headers.get("User-Agent").decode().startswith(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
    )
    assert "Chrome/58." not in request.headers.get("User-Agent").decode()
    assert b"text/html" in request.headers.get("Accept")
    assert request.headers.get("Accept-Language") == b"zh-CN,zh;q=0.9,en;q=0.8"


def test_download_failure_prints_warning_annotation(spider, capsys):
    """告警需带异常类型，并区分 HTTP 错误状态与网络层失败。"""
    from scrapy.http import Response
    from twisted.python.failure import Failure
    from scrapy.spidermiddlewares.httperror import HttpError

    spider.on_download_failed(Failure(TimeoutError("timed out")))
    spider.on_download_failed(Failure(HttpError(Response(spider.source_url, status=403))))

    output = capsys.readouterr().out
    assert "::warning::鸣潮历史页请求失败：TimeoutError: timed out" in output
    assert "::warning::鸣潮历史页请求失败：HttpError" in output
    assert "（HTTP 403）" in output


def test_parse_tolerates_preview_banner_with_string_start_at(spider):
    """上游预告条目 startAt 为 ISO 字符串且无角色，不应让整页解析失败。"""
    preview = {
        "id": "wuwa-3.8-preview",
        "title": "Version 3.8 Preview",
        "kind": None,
        "version": "3.8",
        "phase": None,
        "startAt": "2026-11-06T11:00:00Z",
        "endAt": None,
        "characters": [],
        "art": {"images": []},
    }
    older = make_banner(banner_id="wuwa-1.0-1", version="1.0", start_ms=1716429600000,
                        end_ms=1717639140000, names=("忌炎",))
    newer = make_banner(banner_id="wuwa-3.7-1", version="3.7")
    response = HtmlResponse(
        spider.source_url,
        body=build_flight_html([preview, older, newer]),
        encoding="utf-8",
    )

    items = list(spider.parse(response))

    assert [item["version"] for item in items] == ["3.7上半", "1.0上半"]
