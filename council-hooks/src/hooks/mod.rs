//! The hooks the program carries, one module each. A hook module works on the common model of
//! events and reaches its agent only through `crate::hook::Hook` — it never names an adapter
//! (HK invariant 10, held by `tests/no_hook_knows_an_adapter.rs`).

pub mod agent_telemetry;
pub mod cleanup_dedup;
pub mod completion_check;
pub mod completion_check_fit;
pub mod completion_check_miss;
mod completion_edits;
pub mod context;
mod context_delivery;
pub mod deliver_to_agent;
mod deliver_to_agent_rulebook;
pub mod doc_reminder;
pub mod finish_analysis;
pub mod install_status;
pub mod kb_gate;
mod kb_gate_asked;
mod kb_gate_open;
mod kb_gate_place;
mod kb_gate_refuse;
mod kb_gate_text;
#[cfg(test)]
mod kb_gate_text_parity;
pub mod kb_marker;
pub mod knowledge_provenance;
pub mod knowledge_read;
pub mod knowledge_render_report;
pub mod knowledge_tree;
pub mod project_conventions;
pub mod reanalyze;
pub mod recall_trigger;
mod recall_trigger_ask;
mod rulebook_pages;
pub mod self_update;
mod self_update_install;
pub mod session_link;
pub mod session_marker;
pub mod task_note;
mod telemetry_send;
pub mod update_notice;
pub mod workspace_env_urls;
