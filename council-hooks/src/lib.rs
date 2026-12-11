//! The AI Council hook program: one executable, one subcommand per hook, for every agent whose
//! hook dialect it has an adapter for. A registration names its agent:
//! `council-hooks --agent <id> <hook>`. Every hook Council registers is one of its subcommands; no
//! bash hook is left.
//!
//! A comment here that names a bash function (`hook_session_dir` of `common.sh`, `hook_log.sh`, …)
//! states what a parity test holds: that function, read from the hook package at the reference
//! commit (`tests/support::BASH_REFERENCE`), answers as the program does. The bash files are no
//! longer in the tree.
//!
//! What it does not do: run on its own adapters' word alone — Cursor's adapter is read off its
//! documentation and not checked live (HK-D14).

pub mod adapters;
pub mod agent_tools;
pub mod agents;
pub mod agents_here;
mod agents_hook_layouts;
mod agents_install;
mod agents_install_mcp;
mod agents_retired;
pub mod away;
pub mod bash_reads;
pub mod bridge;
pub mod budget;
pub mod call_file;
pub mod channel;
pub mod channel_probe;
pub mod child;
pub mod cli;
pub mod config;
pub mod council_tools;
pub mod delivery;
pub mod delivery_key;
pub mod detach;
pub mod drain;
pub mod env;
pub mod event;
pub mod exclude;
pub mod fingerprint;
pub mod functions;
pub mod gate_reader;
pub mod git;
pub mod git_facts;
pub mod hook;
pub mod hook_file;
pub mod hooks;
pub mod http;
pub mod install;
pub mod json;
pub mod kb_waiver;
pub mod ledger;
pub mod local_network;
pub mod log;
pub mod mcp_registration;
pub mod outcome;
pub mod owed;
pub mod path_text;
pub mod place;
pub mod placement;
pub mod places;
pub mod plan_work;
pub mod process;
pub mod project;
pub mod project_of;
pub mod purge;
pub mod queue;
pub mod reader_base;
pub mod reanalysis;
pub mod recall_count;
pub mod recall_state;
pub mod refusal;
pub mod render;
pub mod report_machine;
pub mod review_material;
pub mod rulebook;
pub mod rules_render;
pub mod seen;
pub mod side_log;
pub mod state;
pub mod tls;
pub mod tool_answer;
pub mod transcript;
pub mod tree;
pub mod window;
pub mod written;
