# Full installer: fresh workspace release artifacts

A shared Cargo target can contain another checkout's release binaries. If the requested checkout's files predate
that build, Cargo's timestamp fingerprints can report a successful `cargo build --release` without rebuilding the
requested source. Git attribution plus verification that installed bytes match the target does not detect this.
The upgraded-workspace gate reproduced it with 43f1c0e1 and 006dcac7; the actual daily installs were separately
verified to have compiled and installed the correct images.

`full_install.build_release` now runs `cargo clean --release --workspace` before the ordinary release build.
Only workspace-member release artifacts are discarded; dependency artifacts and debug builds remain cached.
Cargo metadata resolves the real `target_directory`, including config files and source-relative environment
settings. That root is pinned for clean and build. As in the Windows installer, Cargo's typed compiler-artifact
messages select the actual executable directory, including a configured target-triple leaf; hashing, packaging
and publication all use it. Every requested binary must be newly built, workspace-owned, correctly named and
inside one target/profile directory. Missing, stale, mismatched or ambiguous artifacts refuse before publication.
A metadata/cleanup/build failure stops before staging or publishing an installed byte. No compiler-log heuristic,
extra receipt protocol, package list or source-timestamp rewriting is needed.

## Regression evidence

`tests/test_full_install_build.py` uses real offline Cargo with two private checkouts, two workspace-owned
packages and an external cached path dependency. The candidate files deliberately predate the old build in their
shared target. The historical plain-build implementation installs `BASE BASE helper cached dependency` instead
of the requested `CANDIDATE CANDIDATE helper cached dependency` (RED). Workspace cleanup makes the real atomic
publishing helper install the candidate output (GREEN), while the external dependency archive retains exactly its
bytes and modification time. Separate guards cover cleanup refusal and full-install call ordering before publish.
A second real-Cargo control leaves an `OLD` executable in the default target while building `NEW` under a
configured target directory, both with and without an explicit host target triple. Production artifact selection
and the real atomic publisher must select `NEW`, not that still-existing `OLD` executable. A relative
`CARGO_TARGET_DIR` override is also resolved against the source root, not the installer's process directory.
All subprocess environments are explicit, model-free and private.

The existing `scripts/test-extension-release.py` private real-installer/TUI fixture also passes. Its copied inputs
now include `restart_offer.py`, already required by the full installer; its deliberately prebuilt/fake-Cargo path
qualifies cutover and recovery mechanics, not compiler provenance. The real-Cargo regression above covers that
separate claim.
