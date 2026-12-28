//! vqro: one lean, standardized layer of workspace primitives over any multiplexer and agent runtime.
//! See `docs/` (start with README.md and decisions D14-D16).

pub mod adapter;
pub mod client;
pub mod transport;
mod commit;
mod commit_timing;
mod identity_timing;
mod identity_commit;
pub mod send_timing;
mod invocation;
pub mod core;
pub mod commands;
pub mod events;
pub mod ext;
pub mod extension_names;
mod ext_log;
pub mod event_log;
mod diagnostic_files;
pub mod paths;
pub mod principal;
pub mod causality;
pub mod provider_client;
pub mod codex;
pub mod claude_code;
pub mod native_process;
pub mod queue;
pub mod limits;
pub mod logs;
pub mod manifest;
pub mod provider;
pub mod program;
pub mod provider_wire;
pub mod bridge_tokens;
mod observation;
mod spawn_fence;
pub mod resource_admission;
pub mod rpc;
pub mod server;
pub mod shutdown;
pub mod machine;
mod build_identity;
pub mod shared_files;
#[cfg(unix)]
pub mod session_observer;
pub mod store;
mod panel_contract;
pub mod operational;
pub mod tui;
pub mod ui_launch;
pub mod ui_model;
pub mod tmux;
pub mod rex;

#[cfg(test)]
#[path = "../tests/support/timing.rs"]
mod test_timing;
