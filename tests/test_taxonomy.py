import time

import pytest
import yaml

from file_watcher.taxonomy import Category, TaxonomyManager

SAMPLE_YAML = """
categories:
  - name: Invoices
    path: Finance/Invoices
    description: Bills, receipts, and payment confirmations from vendors
    keywords: [invoice, receipt, amount due, payment]
  - name: Contracts
    path: Legal/Contracts
    description: Signed agreements, NDAs, terms of service documents
"""


def test_loads_categories_from_yaml(tmp_path):
    path = tmp_path / "categories.yaml"
    path.write_text(SAMPLE_YAML, encoding="utf-8")

    manager = TaxonomyManager(path, reload_interval=999)
    categories = {c.name: c for c in manager.categories()}

    assert set(categories) == {"Invoices", "Contracts"}
    assert categories["Invoices"].path == "Finance/Invoices"
    assert categories["Invoices"].keywords == ["invoice", "receipt", "amount due", "payment"]
    assert categories["Contracts"].keywords == []


def test_missing_file_starts_with_zero_categories(tmp_path):
    manager = TaxonomyManager(tmp_path / "does_not_exist.yaml", reload_interval=999)
    assert manager.categories() == []


def test_malformed_entry_is_skipped_not_fatal(tmp_path):
    path = tmp_path / "categories.yaml"
    path.write_text(
        """
categories:
  - name: Invoices
    path: Finance/Invoices
    description: Bills and receipts
  - path: Missing a name
    description: this entry is malformed
""",
        encoding="utf-8",
    )
    manager = TaxonomyManager(path, reload_interval=999)
    assert [c.name for c in manager.categories()] == ["Invoices"]


def test_embedding_text_combines_description_and_keywords():
    cat = Category(name="Invoices", path="Finance/Invoices", description="Bills and receipts", keywords=["invoice", "payment"])
    assert cat.embedding_text() == "Bills and receipts. invoice, payment"

    no_keywords = Category(name="Contracts", path="Legal/Contracts", description="Signed agreements")
    assert no_keywords.embedding_text() == "Signed agreements"


def test_add_update_remove_persist_to_disk(tmp_path):
    path = tmp_path / "categories.yaml"
    manager = TaxonomyManager(path, reload_interval=999)

    manager.add_category("Invoices", "Finance/Invoices", "Bills and receipts", ["invoice"])
    assert manager.get("Invoices") is not None
    assert path.exists()

    with pytest.raises(ValueError):
        manager.add_category("Invoices", "Finance/Invoices", "duplicate")

    manager.update_category("Invoices", description="Updated description")
    assert manager.get("Invoices").description == "Updated description"

    manager.remove_category("Invoices")
    assert manager.get("Invoices") is None

    with pytest.raises(KeyError):
        manager.remove_category("Invoices")

    # Reloading from disk should reflect the same final state.
    reloaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert reloaded["categories"] == []


def test_on_change_callback_fires_on_reload_with_different_content(tmp_path):
    path = tmp_path / "categories.yaml"
    path.write_text(SAMPLE_YAML, encoding="utf-8")
    manager = TaxonomyManager(path, reload_interval=999)

    calls = []
    manager.on_change(lambda: calls.append(1))

    changed = manager.reload()  # no change since file is identical
    assert changed is False
    assert calls == []

    path.write_text(SAMPLE_YAML + "\n  - name: NewOne\n    path: X/Y\n    description: new\n", encoding="utf-8")
    changed = manager.reload()
    assert changed is True
    assert calls == [1]


def test_hot_reload_background_thread_picks_up_edits(tmp_path):
    path = tmp_path / "categories.yaml"
    path.write_text(SAMPLE_YAML, encoding="utf-8")
    manager = TaxonomyManager(path, reload_interval=0.1)

    calls = []
    manager.on_change(lambda: calls.append(1))
    manager.start_watching()
    try:
        path.write_text(SAMPLE_YAML + "\n  - name: NewOne\n    path: X/Y\n    description: new\n", encoding="utf-8")

        deadline = time.time() + 3
        while time.time() < deadline and manager.get("NewOne") is None:
            time.sleep(0.05)

        assert manager.get("NewOne") is not None
        assert calls
    finally:
        manager.stop_watching()
