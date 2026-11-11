---
title: Sources and capture
description: Capture evidence, inspect Source records, and configure processing.
---

# Sources and capture

Sources preserve evidence before it becomes selected knowledge. A Content Source stores captured text; other Source
types can refer to material supplied by a connector. Work Contracts and Task Outcomes also preserve Source evidence.

## Capture and inspect

1. Choose an existing Scope. The [API Quick Start](../develop/api-quickstart.md) demonstrates content capture through
   `POST /v1/sources/content` and retains the returned Source reference.
2. Use `GET /v1/scopes/{scope_id}/sources` to browse the Source journal, then
   `GET /v1/scopes/{scope_id}/sources/{source_type}/{source_id}` to read the selected Source.
3. To process eligible evidence into Memory, configure a generation model and either scheduled processing or an
   explicit Memory flush. See [Enable extraction and vector search](../get-started/configure-models.md).

A successful capture means evidence was stored; it does not mean extraction succeeded or that the result was worth
keeping. Use Source references to trace a generated result back to its input. Do not retry a capture with changed
content under the same identity as if it were a new observation.

## Choose a capture path

- Agent prompt hooks: use the host-specific capture switch in [Connect Agents](../integrations/index.md).
- Files and object stores: use the [OpenDAL connector](ingest-text-files-with-opendal.md).
- Subject evidence for a Scope profile: follow [Scope profiles](use-profiles.md).
- Application or evaluation events: use the application's adapter; [Bub capture](../integrations/evaluation.md) is opt-in.

Source writes and reads are subject to the selected [Scope and access policy](scopes-and-access.md).

## Complete PDF page evidence

`powercontext.sources.pdf_pages` provides offline parsing and a page Source Definition. Every physical page, including
blank pages, retains the original document SHA-256, a one-based physical page number, and complete extractable text.
Register the Definition, ingest Observations, and use a configured pipeline to write Memory. Search returns exact
citations to real Memory entries; public sample citation checks do not establish parsing quality or Recall@20.

Ordinary Memory bodies have an 8,192 UTF-8 byte limit. Bodies whose direct Source references are all `pdf-page` have
a 4 MiB limit. Exceeding the budget fails the write without truncating the page. Writes, content hashing, readback,
and index rebuilds share this rule; existing short-entry encodings and hashes remain unchanged. Retrieval reads the
current Scope's page inventory and reranks offline, so work grows with page count and total text size. The per-page
budget does not bound the entire Scope's storage or query cost.

The parser applies `/ActualText` at each marked span, including named properties and Form invocations, without changing
global font mappings or guessing missing characters. Standard Unicode ligatures are expanded to their letters.
Existing Sources are not overwritten by upgraded extraction. If an
existing document/digest/physical-page identity has different text after extraction, recapture reports an identity
conflict. Preserve the old evidence and ingest into a separate Scope rather than rewriting historical references.
