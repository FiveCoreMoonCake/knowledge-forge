"""Deterministic builders for DOCX and text-based PDF test fixtures from original text."""

from __future__ import annotations

from pathlib import Path


STRUCTURED_SECTIONS = [
    (1, "第1章 缓存读写基础", "缓存层位于应用实例与持久化存储之间，核心目标是降低高频热点请求的尾延迟并分担底层数据库负载。"),
    (2, "1.1 旁路缓存模式", "在旁路缓存（Cache-Aside）策略中，读请求优先查询缓存：命中则直接返回；未命中则回源读取数据库并将结果回填缓存。写请求则遵循先更新数据库再删除缓存键的顺序。"),
    (3, "1.1.1 穿透与击穿防护", "缓存穿透指大量查询根本不存在的键，常用布隆过滤器或短过期空值占位拦截。缓存击穿指单个超高并发热点键在过期瞬间失效，常用互斥锁单飞回源解决。"),
    (2, "1.2 读写穿透与异步回写", "写穿透由缓存组件同步更新底层存储；异步回写先更新内存页并定期批量刷盘，适合高频计数器场景。"),
    (1, "第2章 分布式分片与副本复制", "当单机内存容量达到上限时，需要将数据按键空间分布到多台缓存节点，并通过主从副本保障高可用。"),
    (2, "2.1 一致性哈希与虚拟节点", "一致性哈希将哈希值映射为环形空间，每个物理节点映射 150 至 200 个虚拟节点以避免数据倾斜。"),
    (2, "2.2 主从异步复制与脑裂防护", "主节点通过复制积压缓冲区异步推送增量命令，并可配置最小同步从节点数限制网络分区脑裂期间的数据丢失。"),
]


def build_sample_docx(out_path: Path) -> Path:
    import docx

    doc = docx.Document()
    for level, heading, body in STRUCTURED_SECTIONS:
        doc.add_heading(heading, level=level)
        doc.add_paragraph(body)
    tbl = doc.add_table(rows=3, cols=3)
    rows_data = [
        ["策略名称", "写入延迟", "典型场景"],
        ["旁路缓存", "中等", "读多写少业务"],
        ["异步回写", "极低", "高频计数聚合"],
    ]
    for r_i, r_vals in enumerate(rows_data):
        for c_i, val in enumerate(r_vals):
            tbl.cell(r_i, c_i).text = val
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path


def build_sample_pdf(out_path: Path) -> Path:
    import pymupdf as fitz

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    y = 60.0
    size_for_lvl = {1: 18.0, 2: 14.0, 3: 12.0}
    toc: list[list] = []
    page_no = 1

    for level, heading, body in STRUCTURED_SECTIONS:
        if y > 720:
            page = doc.new_page(width=595, height=842)
            page_no += 1
            y = 60.0
        hsize = size_for_lvl[level]
        page.insert_text((50, y), heading, fontname="china-s", fontsize=hsize)
        toc.append([level, heading, page_no])
        y += hsize + 10
        rect = fitz.Rect(50, y, 545, y + 80)
        page.insert_textbox(rect, body, fontname="china-s", fontsize=10.0)
        y += 65

    doc.set_toc(toc)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    doc.close()
    return out_path
