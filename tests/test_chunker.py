from liteparse import AnnotationRect, LayoutBlock, LayoutCell, ParsedPage

from doc_intel.chunker import chunk_pages, render_table


def count(s: str) -> int:
    return len(s.split())


def h(level, text, bbox=None):
    return LayoutBlock(kind="heading", text=text, level=level, bbox=bbox)


def p(text, bbox=None):
    return LayoutBlock(kind="paragraph", text=text, bbox=bbox)


def words(n, word="word"):
    return " ".join([word] * n)


def cells(texts):
    return [LayoutCell(text=t) for t in texts]


def tbl(header, rows):
    """Shape liteparse really emits: kind merged_table, header=None, header as rows[0]."""
    all_rows = ([cells(header)] if header else []) + [cells(r) for r in rows]
    return LayoutBlock(kind="merged_table", header=None, rows=all_rows)


def page(n, blocks, label=None):
    return ParsedPage(page_num=n, width=595, height=842, text="", page_label=label, blocks=blocks)


def chunks_of(pages, min_tokens=0, max_tokens=800):
    return chunk_pages(pages, count_tokens=count, min_tokens=min_tokens, max_tokens=max_tokens)


def test_heading_path_and_split():
    out = chunks_of([page(1, [h(1, "Contract"), p(words(60)), h(2, "Payment"), p(words(60))])])
    assert len(out) == 2
    assert out[0].heading_path == ["Contract"]
    assert out[1].heading_path == ["Contract", "Payment"]
    assert out[1].content.startswith("## Payment\n\n")


def test_heading_stack_pops():
    out = chunks_of(
        [page(1, [h(1, "A"), p(words(5)), h(2, "B"), p(words(5)), h(2, "C"), p(words(5))])]
    )
    assert out[-1].heading_path == ["A", "C"]


def test_chunk_spans_pages():
    out = chunks_of([page(1, [h(1, "A"), p(words(10))]), page(2, [p(words(10))])])
    assert len(out) == 1
    assert (out[0].page_start, out[0].page_end) == (1, 2)
    assert out[0].page_labels == ["1", "2"]


def test_chunk_page_labels_use_pdf_labels():
    out = chunks_of([page(1, [p(words(10))], label="iv"), page(2, [p(words(10))])])
    assert out[0].page_labels == ["iv", "2"]


def test_table_is_own_chunk():
    t = tbl(["Item", "Qty", "Price"], [["Bolts", "500", "75"]])
    out = chunks_of([page(1, [p(words(10)), t, p(words(10))])])
    assert [c.type for c in out] == ["text", "table", "text"]
    lines = out[1].content.splitlines()
    assert lines[0] == "| Item | Qty | Price |"
    assert lines[1] == "| --- | --- | --- |"
    assert lines[2] == "| Bolts | 500 | 75 |"


def test_documented_table_kind_with_header_field():
    t = LayoutBlock(kind="table", header=cells(["A", "B"]), rows=[cells(["1", "2"])])
    out = chunks_of([page(1, [t])])
    assert out[0].type == "table"
    assert out[0].content.splitlines()[0] == "| A | B |"


def test_large_table_splits_repeating_header():
    rows = [[f"Item{i}", str(i), f"{i}.00"] for i in range(60)]
    out = chunks_of([page(1, [tbl(["Item", "Qty", "Price"], rows)])], max_tokens=150)
    assert len(out) >= 3
    assert all(c.type == "table" for c in out)
    assert all(c.content.splitlines()[0] == "| Item | Qty | Price |" for c in out)
    assert all(c.token_estimate <= 150 for c in out)
    assert sum(len(c.content.splitlines()) - 2 for c in out) == 60


def test_continued_table_reuses_header_and_stays_one_table():
    first = tbl(["Item", "Qty"], [["a", "1"], ["b", "2"]])
    cont = LayoutBlock(kind="merged_table", header=None, rows=[cells(["c", "3"])])
    out = chunks_of([page(1, [first]), page(2, [cont])])
    assert len(out) == 1
    assert out[0].content.splitlines() == [
        "| Item | Qty |",
        "| --- | --- |",
        "| a | 1 |",
        "| b | 2 |",
        "| c | 3 |",
    ]
    assert (out[0].page_start, out[0].page_end) == (1, 2)


def test_continued_table_drops_repeated_header_row():
    first = tbl(["Item", "Qty"], [["a", "1"]])
    cont = tbl(["Item", "Qty"], [["b", "2"]])
    out = chunks_of([page(1, [first]), page(2, [cont])])
    assert out[0].content.count("| Item | Qty |") == 1
    assert "| b | 2 |" in out[0].content


def test_no_headings_splits_by_size():
    out = chunks_of([page(1, [p(words(100)) for _ in range(20)])], max_tokens=500)
    assert len(out) >= 4
    assert all(c.token_estimate <= 500 for c in out)
    assert all(c.heading_path == [] for c in out)


def test_oversized_paragraph_splits_on_sentences():
    sentence = "one two three four five six seven eight nine ten."
    out = chunks_of([page(1, [p(" ".join([sentence] * 150))])], max_tokens=500)
    assert len(out) >= 3
    assert all(c.token_estimate <= 500 for c in out)
    assert all(c.content.endswith(".") for c in out)
    assert sum(count(c.content) for c in out) == 1500


def test_small_intro_merges_into_subsection():
    out = chunks_of(
        [page(1, [h(1, "Contract"), p(words(10)), h(2, "Payment"), p(words(60))])],
        min_tokens=50,
    )
    assert len(out) == 1
    assert out[0].heading_path == ["Contract", "Payment"]
    assert out[0].content.index("# Contract") < out[0].content.index("## Payment")


def test_bare_heading_merges_into_subsection():
    out = chunks_of([page(1, [h(1, "Contract"), h(2, "Payment"), p(words(60))])], min_tokens=50)
    assert len(out) == 1
    assert out[0].content.startswith("# Contract\n\n## Payment\n\n")
    assert out[0].heading_path == ["Contract", "Payment"]


def test_spec_example_keeps_full_heading_path():
    blocks = [h(1, "Contract"), h(2, "Section 4"), h(3, "Payment terms"), p(words(60))]
    out = chunks_of([page(1, blocks)], min_tokens=50)
    assert len(out) == 1
    assert out[0].heading_path == ["Contract", "Section 4", "Payment terms"]


def test_split_section_has_consistent_path():
    blocks = [h(1, "Contract"), h(2, "Section 4"), p(words(400)), p(words(400))]
    out = chunks_of([page(1, blocks)], min_tokens=50, max_tokens=500)
    assert len(out) == 2
    assert out[0].heading_path == out[1].heading_path == ["Contract", "Section 4"]


def test_small_chunk_not_merged_across_headings():
    out = chunks_of(
        [page(1, [h(2, "A"), p(words(10)), h(2, "B"), p(words(60))])],
        min_tokens=50,
    )
    assert len(out) == 2
    assert out[0].heading_path == ["A"]


def test_small_chunk_not_merged_over_max():
    out = chunks_of(
        [page(1, [h(1, "A"), p(words(10)), h(2, "B"), p(words(95))])],
        min_tokens=50,
        max_tokens=100,
    )
    assert len(out) == 2


def test_figure_and_rule_skipped():
    blocks = [p(words(5)), LayoutBlock(kind="figure", id="1"), LayoutBlock(kind="rule")]
    out = chunks_of([page(1, blocks)])
    assert len(out) == 1
    assert out[0].content == words(5)


def test_empty_document_has_no_chunks():
    assert chunks_of([page(1, [])]) == []


def test_bboxes_union_per_page():
    out = chunks_of(
        [
            page(
                1,
                [
                    p(words(5), AnnotationRect(10, 10, 100, 20)),
                    p(words(5), AnnotationRect(10, 40, 100, 20)),
                ],
            )
        ]
    )
    assert out[0].bboxes == [{"page": 1, "x": 10, "y": 10, "w": 100, "h": 50}]


def test_list_items_rendered():
    blocks = [
        LayoutBlock(kind="list_item", text="apples", level=1, ordered=False, marker="•"),
        LayoutBlock(kind="list_item", text="green", level=2, ordered=False, marker="-"),
        LayoutBlock(kind="list_item", text="first", level=1, ordered=True, marker="1."),
    ]
    out = chunks_of([page(1, blocks)])
    assert out[0].content == "- apples\n  - green\n1. first"


def test_code_block_fenced():
    b = LayoutBlock(kind="code", lines=["x = 1", "y = 2"], lang="python")
    out = chunks_of([page(1, [b])])
    assert out[0].content == "```python\nx = 1\ny = 2\n```"


def test_indexes_sequential_and_ids():
    out = chunks_of([page(1, [h(1, "A"), p(words(5)), h(1, "B"), p(words(5))])])
    assert [c.index for c in out] == list(range(len(out)))
    assert out[1].to_dict("job_X")["id"] == "job_X:0001"


def test_render_table_escapes_pipes_and_newlines():
    md = render_table(None, [cells(["a|b", "c"]), cells(["line1\nline2", "d"])])
    assert md.splitlines()[0] == "| a\\|b | c |"
    assert md.splitlines()[2] == "| line1 line2 | d |"
