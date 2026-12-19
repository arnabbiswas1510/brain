#!/usr/bin/env python3
"""Brain MCP server: private personal tools and scoped summary ingestion.

Network access requires an operator credential, except for minimal process
liveness and the separately authenticated journal API. Local stdio is trusted.
Personal identities, legal templates and recipient defaults belong in private
runtime configuration, never in public tool descriptions or source defaults.
"""

import sys
import importlib
from typing import Any

from mcp.server.fastmcp import FastMCP
from config import SERVER_HOST, SERVER_PORT, DATA_DIR

mcp = FastMCP("Brain", host=SERVER_HOST, port=SERVER_PORT)

import domains.horoscope as _mod_horoscope
import domains.notes as _mod_notes
import domains.finance as _mod_finance
import domains.family as _mod_family
import domains.estate as _mod_estate
import domains.tax as _mod_tax
import domains.logseq as _mod_logseq
import domains.gdrive as _mod_gdrive


def _estate():
    return importlib.reload(_mod_estate)


def _tax():
    return importlib.reload(_mod_tax)


def _finance():
    return importlib.reload(_mod_finance)


# ==================== PRIVATE READINGS ====================

@mcp.tool()
def horoscope_list_family() -> dict:
    """List configured reading subjects and available sections from private data."""
    return _mod_horoscope.horoscope_list_family()


@mcp.tool()
def horoscope_get_reading(person: str) -> str:
    """Read a configured subject's reading; discover identifiers with horoscope_list_family."""
    return _mod_horoscope.horoscope_get_reading(person)


@mcp.tool()
def horoscope_get_remedies(person: str = "") -> str:
    """Read configured practices and guidance, optionally restricted to one subject."""
    return _mod_horoscope.horoscope_get_remedies(person)


@mcp.tool()
def horoscope_search(query: str, person: str = "") -> str:
    """Search private readings, optionally restricted to a configured subject."""
    return _mod_horoscope.horoscope_search(query, person)


@mcp.tool()
def horoscope_get_chapter(chapter_id_or_title: str) -> str:
    """Read a chapter using an identifier or title returned by private reading search."""
    return _mod_horoscope.horoscope_get_chapter(chapter_id_or_title)


# ==================== SECOND BRAIN ====================

@mcp.tool()
def second_brain_search(query: str, limit: int = 8) -> str:
    """Search the configured private notes collection."""
    return _mod_notes.search_second_brain(query, limit)


@mcp.tool()
def second_brain_read_note(title_or_filename: str) -> str:
    """Read a private note by title or filename."""
    return _mod_notes.read_note(title_or_filename)


@mcp.tool()
def second_brain_recent_journals(count: int = 7) -> str:
    """Read recent journals from the configured private notes collection."""
    return _mod_notes.list_recent_journals(count)


@mcp.tool()
def second_brain_append_to_journal(content: str, date: str = "") -> str:
    """Append content to the configured notes backend's journal for a selected date."""
    return _mod_notes.append_to_journal(content, date)


@mcp.tool()
def second_brain_create_or_append_page(page_name: str, content: str) -> str:
    """Create a named note or append content to an existing page."""
    return _mod_notes.create_or_append_page(page_name, content)


@mcp.tool()
def second_brain_add_todo(todo: str, priority: str = "B", page_or_journal: str = "today") -> str:
    """Add a task to a private page or journal, with its requested priority."""
    return _mod_notes.add_todo(todo, priority, page_or_journal)


# ==================== FINANCIAL RECORDS ====================

@mcp.tool()
def finance_summary() -> str:
    """Summarize privately configured financial accounts and assets."""
    return _finance().finance_get_summary()


@mcp.tool()
def finance_accounts(account_type: str = "") -> str:
    """List private accounts, optionally filtered by account type."""
    return _finance().finance_list_accounts(account_type)


@mcp.tool()
def finance_add_account(
    institution: str,
    account_type: str,
    account_mask: str,
    owner: str,
    purpose: str = "",
    notes: str = "",
) -> str:
    """Record an account using a masked account number and an explicit owner."""
    return _finance().finance_add_account(institution, account_type, account_mask, owner, purpose, notes)


# ==================== HOUSEHOLD RECORDS ====================

@mcp.tool()
def family_overview() -> str:
    """Read the privately configured household overview."""
    return _mod_family.family_get_overview()


@mcp.tool()
def family_member_profile(name: str) -> str:
    """Read a configured household member's private profile."""
    return _mod_family.family_get_member_profile(name)


@mcp.tool()
def family_add_note(name: str, note: str) -> str:
    """Append an explicit note to a configured household member's private profile."""
    return _mod_family.family_add_note(name, note)


# ==================== ESTATE PLANNING ====================

@mcp.tool()
def estate_overview() -> str:
    """Read the configured estate plan overview, including available private documents."""
    return _estate().estate_get_overview()


@mcp.tool()
def estate_get_document(doc_type: str) -> str:
    """Compile a private legal template using a configured document ID.

    Public IDs include trust, will_primary and living_will_primary. Existing
    private legacy aliases are resolved by the private profile configuration.
    """
    return _estate().compile_legal_document(doc_type)


@mcp.tool()
def estate_propose_bequest(
    item: str, primary_recipient: str = "", contingent_recipient: str = "", notes: str = "",
) -> dict:
    """Propose a bequest for approval; omitted recipients resolve from private configuration."""
    return _estate().estate_propose_bequest(item, primary_recipient, contingent_recipient, notes)


@mcp.tool()
def estate_propose_fiduciary_update(
    successor_guardian: str = "",
    alternate_guardian: str = "",
    successor_executor: str = "",
    successor_trustee: str = "",
    successor_poa_agent: str = "",
) -> dict:
    """Propose only the supplied fiduciary or guardianship changes for approval."""
    changes = {
        key: value for key, value in {
            "successor_guardian": successor_guardian,
            "alternate_guardian": alternate_guardian,
            "successor_executor": successor_executor,
            "successor_trustee": successor_trustee,
            "successor_poa_agent": successor_poa_agent,
        }.items() if value
    }
    return _estate().estate_propose_change(
        section="guardians_and_fiduciaries",
        summary=f"Update Fiduciaries / Minor Guardianship: {', '.join(f'{k}={v}' for k, v in changes.items())}",
        proposed_changes=changes,
    )


@mcp.tool()
def estate_propose_living_will_update(
    person: str,
    terminal_or_permanently_unconscious_preference: str = "",
    pain_and_comfort_care: str = "",
    artificial_nutrition_hydration: str = "",
    organ_donation: str = "",
    alternate_healthcare_representative: str = "",
) -> dict:
    """Propose changes for a privately configured person; never guess a subject from a name."""
    return _estate().estate_propose_living_will_update(
        person, terminal_or_permanently_unconscious_preference, pain_and_comfort_care,
        artificial_nutrition_hydration, organ_donation, alternate_healthcare_representative,
    )


# ==================== TAX RECORDS ====================

@mcp.tool()
def tax_overview() -> str:
    """Read the configured private tax planning overview."""
    return _tax().tax_get_overview()


@mcp.tool()
def tax_get_section(section: str = "all") -> str:
    """Read a configured tax portal section, or all available sections."""
    return _tax().tax_get_portal_section(section)


@mcp.tool()
def tax_add_expense(
    date: str, year: int, entity: str, category: str, vendor: str, amount: float, notes: str = "",
) -> dict:
    """Record an expense for an explicitly supplied private entity and tax year."""
    return _tax().add_tax_expense(date, year, entity, category, vendor, amount, notes)


@mcp.tool()
def tax_update_amendment_status(amend_id: str, status: str) -> dict:
    """Update an existing private tax amendment's status."""
    ok = _tax().update_amendment_status(amend_id, status)
    return {"ok": ok, "amend_id": amend_id, "status": status}


# ==================== LOGSEQ DATABASE ====================

@mcp.tool()
def logseq_status() -> str:
    """Inspect the configured Logseq graph's snapshot, encryption and API connectivity."""
    return _mod_logseq.logseq_status()


@mcp.tool()
def logseq_search(query: str, limit: int = 10) -> str:
    """Search the configured private Logseq database."""
    return _mod_logseq.logseq_search(query, limit)


@mcp.tool()
def logseq_read_page(page_or_journal: str, max_blocks: int = 300, include_uuids: bool = False) -> str:
    """Read a Logseq page or native journal, optionally including block UUIDs."""
    return _mod_logseq.logseq_read_page(page_or_journal, max_blocks, include_uuids)


@mcp.tool()
def logseq_recent_journals(count: int = 7) -> str:
    """Read recent native journals from the configured private Logseq database."""
    return _mod_logseq.logseq_recent_journals(count)


@mcp.tool()
def logseq_list_pages(query: str = "", limit: int = 50) -> str:
    """List Logseq pages, optionally matching a title query."""
    return _mod_logseq.logseq_list_pages(query, limit)


@mcp.tool()
def logseq_get_backlinks(page_name: str, limit: int = 25) -> str:
    """Read backlinks to a selected Logseq page."""
    return _mod_logseq.logseq_get_backlinks(page_name, limit)


@mcp.tool()
def logseq_list_tags(query: str = "", limit: int = 100) -> str:
    """List native Logseq tags and their identifiers."""
    return _mod_logseq.logseq_list_tags(query, limit)


@mcp.tool()
def logseq_list_properties(query: str = "", limit: int = 100) -> str:
    """List native Logseq property definitions and identifiers."""
    return _mod_logseq.logseq_list_properties(query, limit)


@mcp.tool()
def logseq_list_tasks(status: str = "", priority: str = "", limit: int = 50) -> str:
    """List Logseq tasks, optionally filtered by status and priority."""
    return _mod_logseq.logseq_list_tasks(status, priority, limit)


@mcp.tool()
def logseq_append_to_journal(
    content: str = "", date: str = "today", blocks: list[dict[str, Any]] | None = None,
) -> str:
    """Append Markdown or block trees to an existing native journal; never substitute an ordinary page."""
    return _mod_logseq.logseq_append_to_journal(content, date, blocks)


@mcp.tool()
def logseq_create_or_append_page(
    page_name: str, content: str = "", blocks: list[dict[str, Any]] | None = None, position: str = "append",
) -> str:
    """Create a named Logseq page or insert content or block trees into an existing page."""
    return _mod_logseq.logseq_create_or_append_page(page_name, content, blocks, position)


@mcp.tool()
def logseq_create_page(title: str) -> str:
    """Create a named Logseq page."""
    return _mod_logseq.logseq_create_page(title)


@mcp.tool()
def logseq_update_page(page_id_or_name: str, new_title: str) -> str:
    """Rename an existing Logseq page by UUID or name."""
    return _mod_logseq.logseq_update_page(page_id_or_name, new_title)


@mcp.tool()
def logseq_delete_page(page_id_or_name: str) -> str:
    """Delete a selected Logseq page and its content."""
    return _mod_logseq.logseq_delete_page(page_id_or_name)


@mcp.tool()
def logseq_insert_blocks(
    target_id_or_page: str, content: str = "", blocks: list[dict[str, Any]] | None = None,
    position: str = "append", as_children: bool = True,
) -> str:
    """Insert Markdown or structured block trees at an explicit page or block target."""
    return _mod_logseq.logseq_insert_blocks(target_id_or_page, content, blocks, position, as_children)


@mcp.tool()
def logseq_update_block(block_id: str, title: str, is_named_entity: bool = False) -> str:
    """Replace the title of a selected Logseq block."""
    return _mod_logseq.logseq_update_block(block_id, title, is_named_entity)


@mcp.tool()
def logseq_delete_block(block_id: str) -> str:
    """Delete a selected Logseq block."""
    return _mod_logseq.logseq_delete_block(block_id)


@mcp.tool()
def logseq_move_blocks(block_ids: list[str], target_id: str, position: str = "last-child") -> str:
    """Move explicitly selected Logseq blocks relative to a target."""
    return _mod_logseq.logseq_move_blocks(block_ids, target_id, position)


@mcp.tool()
def logseq_create_task(
    title: str, page_or_journal: str = "today", status: str = "todo",
    priority: str = "", scheduled: str = "", deadline: str = "",
) -> str:
    """Create a native task with optional priority, schedule and deadline."""
    return _mod_logseq.logseq_create_task(title, page_or_journal, status, priority, scheduled, deadline)


@mcp.tool()
def logseq_set_block_property(block_id: str, property_id_or_name: str, value: Any) -> str:
    """Set a native typed property, including tags, on an explicitly selected block."""
    return _mod_logseq.logseq_set_block_property(block_id, property_id_or_name, value)


@mcp.tool()
def logseq_delete_block_property(block_id: str, property_id_or_name: str) -> str:
    """Remove one property from an explicitly selected Logseq block."""
    return _mod_logseq.logseq_delete_block_property(block_id, property_id_or_name)


@mcp.tool()
def logseq_batch_set_block_properties(
    entries: list[dict[str, Any]], reset_existing_values: bool = False,
) -> str:
    """Set properties on explicit block targets; optionally replace existing values."""
    return _mod_logseq.logseq_batch_set_block_properties(entries, reset_existing_values)


@mcp.tool()
def logseq_batch_delete_block_properties(entries: list[dict[str, Any]]) -> str:
    """Remove specified properties from explicit Logseq block targets."""
    return _mod_logseq.logseq_batch_delete_block_properties(entries)


@mcp.tool()
def logseq_create_tag(title: str) -> str:
    """Create a native Logseq tag."""
    return _mod_logseq.logseq_create_tag(title)


@mcp.tool()
def logseq_update_tag(tag_id_or_name: str, new_title: str) -> str:
    """Rename an existing native Logseq tag."""
    return _mod_logseq.logseq_update_tag(tag_id_or_name, new_title)


@mcp.tool()
def logseq_delete_tag(tag_id_or_name: str) -> str:
    """Delete a selected native Logseq tag."""
    return _mod_logseq.logseq_delete_tag(tag_id_or_name)


@mcp.tool()
def logseq_create_property(
    title: str, prop_type: str = "default", cardinality: str = "db.cardinality/one",
) -> str:
    """Create a native typed property definition with an explicit cardinality."""
    return _mod_logseq.logseq_create_property(title, prop_type, cardinality)


@mcp.tool()
def logseq_update_property(
    property_id_or_name: str, title: str = "", prop_type: str = "", cardinality: str = "",
) -> str:
    """Update a native property's title, type or cardinality."""
    return _mod_logseq.logseq_update_property(property_id_or_name, title, prop_type, cardinality)


@mcp.tool()
def logseq_delete_property(property_id_or_name: str) -> str:
    """Delete a selected native property definition."""
    return _mod_logseq.logseq_delete_property(property_id_or_name)


# ==================== GOOGLE DRIVE: READ ONLY ====================

@mcp.tool()
def gdrive_status() -> str:
    """Inspect the configured Google Drive connection and account availability."""
    return _mod_gdrive.gdrive_status()


@mcp.tool()
def gdrive_search(query: str, mime_type: str = "", folder_id: str = "", limit: int = 15) -> str:
    """Search private Drive files by name or content, optionally filtering by type or folder."""
    return _mod_gdrive.gdrive_search(query, mime_type, folder_id, limit)


@mcp.tool()
def gdrive_list_folder(folder_id: str = "root", limit: int = 50) -> str:
    """List a selected private Drive folder without modifying files."""
    return _mod_gdrive.gdrive_list_folder(folder_id, limit)


@mcp.tool()
def gdrive_get_metadata(file_id: str) -> str:
    """Read metadata for an explicitly selected Drive file."""
    return _mod_gdrive.gdrive_get_metadata(file_id)


@mcp.tool()
def gdrive_read_file(file_id: str, max_chars: int = 25000) -> str:
    """Read or export supported Drive documents as text, subject to a character limit."""
    return _mod_gdrive.gdrive_read_file(file_id, max_chars)


# ==================== ENTRYPOINT ====================

if __name__ == "__main__":
    if any(arg in sys.argv for arg in ("--sse", "--http", "--streamable-http", "--all")):
        import uvicorn
        from journaling.service import create_app

        combined_app = create_app(mcp, _mod_logseq, DATA_DIR)
        print(f"Starting Brain MCP server on {SERVER_HOST}:{SERVER_PORT}")
        # Query credentials must be rejected without first entering an access log.
        uvicorn.run(combined_app, host=SERVER_HOST, port=SERVER_PORT,
                    log_level="info", access_log=False)
    else:
        mcp.run(transport="stdio")
