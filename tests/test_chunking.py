"""Chunking: each test is a document that the previous splitter got wrong, or a rule the new one must keep."""
import json
import random
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.ingestion.parsers as parsers
import src.ingestion.pipeline as pipe_mod
from config import Config
from src.db.models import Base, Document
from src.ingestion.chunking import Section, build_chunks, count_tokens, cut_text, markdown_sections, split_units
from src.ingestion.parsers import ConfluenceParser, ExcelCSVParser, PDFParser, SlackParser
from src.retrieval.search import drop_repeats, read_sections

SENTENCE = "Employees must submit the travel request through the portal before booking any transport. "
# Chunk text also has a line with the document and its headings.
MAX_CHUNK = Config.CHUNK_TOKENS + 60


def parse(parser, tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return parser.parse(str(path), allowed_groups=["HR"])


def texts(chunks):
    return [chunk["text_content"] for chunk in chunks]


# ---- Markdown ----

def test_fact_at_the_end_of_a_long_section_is_in_a_small_chunk(tmp_path):
    body = SENTENCE * 60 + "The hotel limit in Mumbai is 9000 rupees per night."
    chunks = parse(ConfluenceParser(), tmp_path, "travel.md", f"# Travel Policy\n\n## Expenses\n{body}\n")

    assert len(chunks) > 1
    assert all(count_tokens(text) <= MAX_CHUNK for text in texts(chunks))
    assert "hotel limit" in chunks[-1]["text_content"]
    assert all(text.startswith("travel.md > Travel Policy > Expenses\n\n") for text in texts(chunks))
    assert "hotel limit" in chunks[0]["section_text"], "the model reads the whole section around a match"


def test_same_heading_under_two_countries_keeps_the_country(tmp_path):
    chunks = parse(ConfluenceParser(), tmp_path, "hr.md",
                   "# Germany\n## Annual Leave\n30 days.\n# India\n## Annual Leave\n18 days.\n")

    assert texts(chunks) == ["hr.md > Germany > Annual Leave\n\n30 days.", "hr.md > India > Annual Leave\n\n18 days."]
    assert chunks[0]["section_text"] is None, "a section that fits in one chunk is not stored twice"


def test_comments_in_code_are_not_headings(tmp_path):
    code = "```bash\n# stop the service\nsystemctl stop api\n# start it\nsystemctl start api\n```"
    chunks = parse(ConfluenceParser(), tmp_path, "run.md", f"# Deploy\nRun this:\n{code}\nThen check health.\n")

    assert texts(chunks) == [f"run.md > Deploy\n\nRun this:\n{code}\nThen check health."]


def test_heading_without_text_is_kept_only_when_nothing_deeper_names_it():
    sections = markdown_sections("# Policy\n## Office closed on Friday\n## C#\ntext\n## Leave ##\ntext", "a.md")

    assert [s.path for s in sections] == [
        "a.md > Policy > Office closed on Friday", "a.md > Policy > C#", "a.md > Policy > Leave"]


@pytest.mark.parametrize("text", [
    "SERVICES AGREEMENT FOR PUNE\n\n9. Notice period\n\n9.1 Some text.\n\n9.2 The period is 45 days.\n",
    "**Services agreement for Pune**\n\n**Notice period**\n\nSome text.\n\nThe period is 45 days.\n",
    "Services agreement for Pune\n===\n\nNotice period\n-------------\nSome text.\n\nThe period is 45 days.\n",
    "SERVICES AGREEMENT FOR PUNE\n\nNOTICE PERIOD\nSome text.\n\nThe period is 45 days.\n",
])
def test_headings_written_without_hash_name_their_section(text):
    """Text from Word marks headings by numbers, bold, underlines or capitals. The title stays above every clause."""
    path = markdown_sections(text, "agr.md")[-1].path.lower()

    assert path in ("agr.md > services agreement for pune > notice period",
                    "agr.md > services agreement for pune > 9. notice period")


def test_numbered_clauses_nest_and_other_styles_go_below_them():
    text = ("1. DEFINITIONS\n\nWords.\n\n2. Payment\n\n2.1 Late Payment\n\nText.\n\n**Interest**\n\nText.\n\n"
            "3. Term\n\n3.1 x.\n")

    assert [s.path for s in markdown_sections(text, "a.md")] == [
        "a.md > 1. DEFINITIONS",
        "a.md > 2. Payment > 2.1 Late Payment",
        "a.md > 2. Payment > 2.1 Late Payment > Interest",
        "a.md > 3. Term",
    ]


@pytest.mark.parametrize("text", [
    "Steps:\n\n1. Open the valve\n\n2. Close the door\n\n3. Sign the record\n",  # numbered steps
    "**Note:** keep the door shut.\n\n**Important:**\nWear gloves.\n",  # labels
    "SOP-1001\n\nAC-4411 MX-2002\n",  # codes
    "---\ntitle: Leave\n---\nText.\n",  # front matter
    "| A | B |\n|---|---|\n| 1 | 2 |\n",  # table
    "OK.\n\nShort sentence here.\n\nThis line ends with a colon:\n- item\n",
    "- first item\n---\nText.\n",  # a list item above a rule
    "Text that runs on\nNOTICE PERIOD in the middle of a paragraph\n",
])
def test_lines_that_only_look_like_headings_stay_text(text):
    sections = markdown_sections(text, "a.md")

    assert [s.path for s in sections] == ["a.md"]
    assert "".join(sections[0].units) == text


def test_headings_written_without_hash_are_redacted():
    sections = markdown_sections("**Leave of Jane Doe**\n\nText.\n\n**Pay**\n\nText.\n", "a.md",
                                 lambda text: text.replace("Jane Doe", "<PERSON>"))

    assert [s.path for s in sections] == ["a.md > Leave of <PERSON>", "a.md > Leave of <PERSON> > Pay"]


def test_long_markdown_table_repeats_its_heading_in_every_chunk():
    table = "| Country | Days |\n|---|---|\n" + "".join(f"| Country number {i} | {i} |\n" for i in range(300))
    chunks = build_chunks(markdown_sections("# Leave\n" + table, "t.md"), ["HR"])

    assert len(chunks) > 2
    assert all("| Country | Days |\n|---|---|" in text for text in texts(chunks))
    for i in range(300):
        assert any(f"| Country number {i} | {i} |\n" in text + "\n" for text in texts(chunks))


def test_pii_is_redacted_in_text_headings_and_sections(tmp_path):
    chunks = parse(ConfluenceParser(), tmp_path, "c.md",
                   "# Contact alice@example.com\n" + SENTENCE * 60 + "Write to bob@example.com.\n")

    stored = json.dumps(chunks)
    assert "alice@example.com" not in stored and "bob@example.com" not in stored
    assert "<EMAIL_ADDRESS>" in chunks[-1]["section_text"]


@pytest.mark.parametrize("heading", ["Sick Leave", "Getting Started", "Quick Start", "Gift Policy", "Batch Records"])
def test_ordinary_headings_are_not_redacted_as_people(tmp_path, heading):
    chunks = parse(ConfluenceParser(), tmp_path, "h.md", f"# {heading}\nRequests go to the line manager.\n")

    assert texts(chunks) == [f"h.md > {heading}\n\nRequests go to the line manager."]


@pytest.mark.parametrize("name", ["John Smith", "Priya Sharma", "Rahul Verma", "Fatima Khan", "Sarah Connor"])
def test_people_in_headings_are_still_redacted(tmp_path, name):
    chunks = parse(ConfluenceParser(), tmp_path, "h.md",
                   f"# Review: {name}\n## Sick Leave\nRequests go to the line manager.\n")

    assert name.split()[1] not in chunks[0]["text_content"]
    assert "Sick Leave" in chunks[0]["text_content"]


# ---- Splitting rules ----

def test_no_text_is_lost_and_no_group_is_too_long():
    rng = random.Random(7)
    alphabet = ["word", "Überstunden", "रुपये", "休暇", "a" * 300, "9,000.50", "x. ", "\n", "\n\n", "?! ", "\t"]
    for _ in range(200):
        text = " ".join(rng.choices(alphabet, k=rng.randint(1, 400)))
        pieces = cut_text(text, 50)
        assert "".join(pieces) == text
        assert all(count_tokens(piece) <= 50 for piece in pieces)
        assert all(count_tokens("".join(group)) <= 50 for group in split_units([text], 50, 10))


def test_neighbouring_chunks_overlap_by_whole_sentences():
    units = [f"Rule {i} applies to every office in the region. " for i in range(40)]
    groups = split_units(units, 100, 20)

    assert all(group[0] == before[-1] for before, group in zip(groups, groups[1:], strict=False))


def test_sections_longer_than_the_reading_size_are_split(monkeypatch):
    monkeypatch.setattr(Config, "SECTION_TOKENS", 500)
    chunks = build_chunks([Section("a.md", [SENTENCE * 100])], ["HR"])

    assert all(count_tokens(c["section_text"]) <= 510 for c in chunks if c["section_text"])
    assert len({c["section_text"] for c in chunks}) > 1
    assert [c["chunk_index"] for c in chunks] == list(range(len(chunks)))


# ---- Slack ----

def message(ts, text, user="U1", thread=None):
    return {"user": user, "ts": str(ts), "text": text, **({"thread_ts": str(thread)} if thread else {})}


def test_busy_channel_is_split_between_messages(tmp_path):
    chunks = parse(SlackParser(), tmp_path, "s.json", [
        message(1700000000 + i * 120, f"Message number {i} about release planning and the customer migration.")
        for i in range(240)])

    assert len(chunks) > 10
    assert all(count_tokens(text) <= MAX_CHUNK for text in texts(chunks))
    for i in range(240):
        assert any(f"User U1: Message number {i} about release" in text for text in texts(chunks))


def test_late_reply_stays_with_its_question(tmp_path):
    chunks = parse(SlackParser(), tmp_path, "t.json", [
        message(1700000000, "What is the VPN address?", thread=1700000000),
        message(1700000060, "Lunch is here.", "U3"),
        message(1700007200, "vpn.example.test", "U2", thread=1700000000)])

    assert texts(chunks) == [
        "[Slack Conversation 0, 2023-11-14]\n\nUser U1: What is the VPN address?\nUser U2: vpn.example.test",
        "[Slack Conversation 1, 2023-11-14]\n\nUser U3: Lunch is here."]


def test_messages_outside_threads_are_split_at_a_gap(tmp_path):
    chunks = parse(SlackParser(), tmp_path, "g.json",
                   [message(1000, "one"), message(1500, "two"), message(2100, "three")])

    assert [text.count("User") for text in texts(chunks)] == [2, 1]


# ---- Tables ----

def test_row_too_long_for_a_chunk_repeats_its_first_cell(tmp_path):
    chunks = parse(ExcelCSVParser(), tmp_path, "t.csv", f'Policy,Text\nTravel,"{SENTENCE * 50}"\nLeave,Short\n')

    assert len(chunks) > 2
    assert all(count_tokens(text) <= MAX_CHUNK for text in texts(chunks))
    assert all("Policy: Travel; Text: " in text or "Policy: Travel; " in text for text in texts(chunks)[:-1])
    assert "Policy: Leave; Text: Short" in chunks[-1]["text_content"]
    assert all(chunk["section_text"] is None for chunk in chunks)


# ---- PDF ----

class Element:
    def __init__(self, category, text, page):
        self.category, self.text, self.metadata = category, text, SimpleNamespace(page_number=page)

    def __str__(self):
        return self.text


def test_pdf_chunks_name_their_title_and_page(tmp_path, monkeypatch):
    monkeypatch.setattr(parsers, "partition", lambda **_: [
        Element("Header", "Confidential header", 1),
        Element("Title", "Expenses", 1), Element("NarrativeText", SENTENCE * 40, 1),
        Element("Title", "Hotels", 2), Element("NarrativeText", "The limit is 9000 rupees.", 2),
        Element("Title", "Meals", 2), Element("NarrativeText", "The limit is 1200 rupees.", 2)])

    chunks = PDFParser().parse(str(tmp_path / "tmp123"), allowed_groups=["HR"], filename="travel.pdf")

    assert chunks[0]["text_content"].startswith("Document: travel.pdf, page 1 > Expenses\n\n")
    assert chunks[-1]["text_content"] == (
        "Document: travel.pdf, page 2 > Hotels\n\nHotels\n\nThe limit is 9000 rupees.\n\n"
        "Meals\n\nThe limit is 1200 rupees.")
    assert "Confidential header" not in json.dumps(chunks)


# ---- Versions and duplicates ----

@pytest.fixture
def pipeline(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    qdrant = MagicMock()
    monkeypatch.setattr(pipe_mod, "qdrant_client", qdrant)
    monkeypatch.setattr(pipe_mod, "redis_client", None)
    pipeline = pipe_mod.IngestionPipeline.__new__(pipe_mod.IngestionPipeline)
    pipeline.model = MagicMock()
    pipeline.model.encode.side_effect = lambda texts, **_: {
        "dense_vecs": [MagicMock(tolist=lambda: [0.1]) for _ in texts], "lexical_weights": [{"a": 1.0} for _ in texts]}
    pipeline.parsers = {"confluence": ConfluenceParser()}
    db = sessionmaker(bind=engine)()
    yield pipeline, db, qdrant
    db.close()


def test_uploading_a_file_again_replaces_the_old_version(pipeline, monkeypatch):
    """Stored uploads have a random prefix. It used to make every upload a new document beside the old one."""
    ingest, db, qdrant = pipeline
    contents = iter(["# Leave\nEmployees get 18 days.", "# Leave\nEmployees get 20 days."])

    def download(_bucket, _name, path):
        with open(path, "w", encoding="utf-8") as f:
            f.write(next(contents))

    monkeypatch.setattr("minio.Minio", lambda *_a, **_k: SimpleNamespace(fget_object=download))
    for prefix in ("11111111-2222-4333-8444-555555555555", "99999999-2222-4333-8444-555555555555"):
        ingest.ingest_file(db, f"minio://documents/{prefix}_leave.md", "confluence", allowed_groups=["HR"])

    versions = db.query(Document).order_by(Document.version).all()
    assert [(d.filename, d.version, d.is_active) for d in versions] == [("leave.md", 1, 0), ("leave.md", 2, 1)]
    assert qdrant.set_payload.call_args.kwargs["payload"] == {"is_active": False}
    point = qdrant.upsert.call_args.kwargs["points"][0]
    assert point.payload["text"] == "leave.md > Leave\n\nEmployees get 20 days."


def test_near_identical_policies_are_both_stored(pipeline, tmp_path):
    """The previous check dropped the second one: the texts are 95% the same."""
    ingest, db, qdrant = pipeline
    stored = []
    for city, days in (("Berlin", 30), ("Pune", 18)):
        path = tmp_path / f"{city}.md"
        path.write_text(f"## Annual Leave\nEmployees in {city} get {days} days. {SENTENCE * 5}", encoding="utf-8")
        ingest.ingest_file(db, str(path), "confluence", allowed_groups=["HR"])
        stored += [p.payload["text"] for p in qdrant.upsert.call_args.kwargs["points"]]

    assert "Berlin get 30 days" in stored[0] and "Pune get 18 days" in stored[1]


def result(text, document=1, section=None):
    return {"text": text, "document_id": document, "section_text": section}


def test_only_exact_repeats_are_dropped_from_results():
    berlin, copy = result("a.md > Leave\n\n30 days."), result("copy.md > Leave\n\n30  days.", 2)
    pune, other_path = result("b.md > Leave\n\n18 days."), result("c.md > India > Leave\n\n30 days.", 3)

    assert drop_repeats([berlin, copy, pune, other_path]) == [berlin, pune, other_path]


def test_best_results_show_their_section_once():
    found = read_sections([
        result("chunk 2", section="S1"), result("chunk 3", section="S1"), result("short"),
        result("chunk", 2, "S2"), result("chunk", 3, "S3"), result("chunk", 4, "S4")], limit=5)

    assert [r["text"] for r in found] == ["S1", "short", "S2", "S3", "chunk"]
    assert all("section_text" not in r for r in found)
