# Distribution and third-party software

This local review candidate contains project source, a build recipe, synthetic fixtures and documentation. It supplies no bundled client executable, image, browser, installer, access token, account or client subscription. Project licensing, attribution, contributor permissions, trademarks and the initial publication identity await owner review. A reconstruction placeholder is an operational label. It does not replace author credit or establish permission to redistribute.

| Component | Where it enters | Review before distribution |
| --- | --- | --- |
| Docker Desktop, BuildKit, Linux base and system packages | Host and Dockerfile | Confirm supported platform, applicable use terms, package notices, source obligations and platform digests |
| Node, npm, Python, pip and document tools | Image layers | Record resolved versions, integrity metadata, native libraries, fonts and direct and transitive notices |
| Claude Code and Codex CLI | Versioned npm inputs | Confirm package provenance, client and service terms, access and redistribution rights separately |
| Antigravity and Cursor | Optional vendor installation scripts, each requiring a separately authenticated digest | Review script licenses, downloaded binaries, updates, account terms and redistribution restrictions |
| Orca | Optional host application | Obtain separately from an authorized source and verify CLI compatibility |
| GitHub Actions checkout | Workflow dependency at a full commit | Reconfirm the pinned revision, runner trust and action permissions before enabling CI |

The Dockerfile names the two external installer locations. A checked script hash only authenticates the reviewed script bytes. It does not pin the payload URLs, transitive dependencies, release infrastructure or future service behavior. See [build verification](docs/operations.md). Treat building locally, repackaging an image, offering a hosted service and distributing source as separate review decisions. Retain all applicable notices. No third-party endorsement is implied.

The owner can consider keeping the project private, writing specific distribution terms, or evaluating standard licenses such as MIT, Apache-2.0 or GPL-3.0 after checking compatibility. No option is selected in this tree.

The optional capability comparison uses Node.js built-ins with a local JSON inventory of interface names. The interface observations and synthetic test messages do not include the Orca executable, a copy of a vendor client or a credential store. The dedicated session feature relies on compatible Codex CLI behavior. Remote Control is a separate Claude Code feature subject to its provider, account and settings. Review third-party terms, notices, attribution and the right to distribute each component before publishing. No hosted access is granted by this source tree.
