# Pre-Sales Copilot

Reads a customer tender/spec and one or more OEM brochures/offers, and produces a **cited compliance
matrix** in Excel. Every row carries a status, the offered value, a verbatim quote and the PDF page.
Nothing is trained locally: the laptop only runs Python; Gemini does the language work via API.

## Setup (Windows/Mac/Linux, Python 3.11+)
```
python -m venv .venv
.venv\Scripts\activate          # Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env          # Mac/Linux: cp .env.example .env   then put your key in .env
```
Get a key in Google AI Studio. Keep it only in `.env`. The default model is configurable with
`GEMINI_MODEL`; monitor AI Studio quota before running large tenders.

## Use

### Web application

```bash
uvicorn webapp:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`, upload a tender and one or more manufacturer documents, then download the generated Excel matrix. Set `GEMINI_API_KEY` in `.env` first. Set `COPILOT_ACCESS_PASSWORD` to enable HTTP Basic authentication. For a hosted deployment, configure both values as private environment variables; never commit `.env`.

The included `render.yaml` is a deployment starting point for Render. Add a strong `COPILOT_ACCESS_PASSWORD` in the Render dashboard before use. The app persists job state and files on local disk and is intended for a single server process with persistent disk; it is not a Vercel serverless job system or a horizontally scaled deployment.

### CLI
```
python cli.py parse path/to/brochure.pdf                          # inspect chunks without API use
python cli.py run --tender path/to/tender.docx --brochure path/to/offer.pdf --out out/matrix.xlsx
python cli.py eval --results out/matrix.json --gold path/to/reviewer_gold.json
python -m pytest -q tests                                        # no API needed
```
Repeat `--brochure` to compare several products: one sheet per product plus a Summary sheet.
Set `EMBED_BACKEND=local` in `.env` to use offline embeddings and save API quota.

## How it works
1. `ingest.py` - PDF/DOCX/XLSX to page-tagged chunks. Letterheads removed, chunks follow headings,
   "not included / excluded" lists are *pinned* (always shown to the matcher).
2. `requirements_extract.py` - Gemini splits the tender into atomic, verbatim requirements (JSON).
3. `retrieve.py` - hybrid search (embeddings + keyword/number overlap) per requirement.
4. `match.py` - Gemini returns status, offered value, chunk id, verbatim quote, reasoning, confidence.
5. `verify.py` - code checks the quote, its numbers, numeric coverage of required values, source type,
   and confidence. Unsupported claims are downgraded. API failures and not-run rows have separate run states.
6. `export.py` - Excel with colour-coded status, reviewer-override dropdown, effective status and a
   "tender form entry" (YES / NO / REVIEW) driven by formulas.

## Known limitations
- Tests use generated synthetic PDF/DOCX documents and do not require customer files or a Gemini key.
- API quota exhaustion is recorded separately from compliance status; successful provider responses
  are cached and reused on reruns. Once quota is exhausted, remaining rows are marked not run.
- Selective local OCR supports image-only and hidden-text-layer scans with Tesseract. Mixed-layout image tables are not yet extracted. OCR evidence and tender requirements require human review; OCR is not independently accuracy-certified.
- DOCX and legacy DOC text has no verified physical page number; XLSX uses sheet index rather than page. Precise paragraph/cell citations are future work.
- Gold evaluation files are user-provided and are not included in the repository; verify any gold matrix before treating it as authoritative.
- Free-tier Gemini may use inputs to improve Google products: avoid confidential tenders on it.
- This is a drafting aid. An engineer must review every row before anything goes to a customer.

## V2 ingestion checkpoint

Install system tools for the new local paths: on Debian/Ubuntu, `sudo apt-get install tesseract-ocr tesseract-ocr-eng antiword`. On macOS, install Tesseract and antiword through an available package manager, or convert legacy DOC to DOCX locally. Set `COPILOT_OCR_LANG` to an installed Tesseract language code (default `eng`). Native PDFs need neither OCR nor a model call for parsing. The PDF reader limits documents to 150 pages and OCR to 40 pages, with bounded raster size and subprocess timeout. Failed OCR stops ingestion rather than silently omitting the page. Word and OCR text can contain transcription or layout errors. A full-page hidden text layer is re-read locally, but complex embedded image tables, multi-column order, and exact quote-level bounding boxes still need work.

### Private evaluation protocol

Keep original tender files, manufacturer files, supplier compliance sheets, extracted text, caches, and gold labels outside the public repository. Never send confidential or unapproved documents to a model provider. First run `python cli.py parse PATH` locally to inspect ingestion (this prints source excerpts locally); then compare independently reviewed requirements and evidence with the output of an authorized provider run. A supplier's self-declared compliance is a separate reference, not independent truth. Missing technical annexures or offer-specific commitments must be reported as missing evidence, not invented. Maintain a held-out test set and retain synthetic regression tests. Record citation accuracy, extraction coverage, false compliant decisions, abstentions, and run completion separately. Do not claim real-world compliance accuracy until this evaluation has been performed.

This branch is not a production deployment. The application still requires a private persistent backend and configured model access for end-to-end assessment. The existing Vercel build is not validated for persistent jobs or local OCR.

### V2 source provenance checkpoint

Native, unrotated PDF pages now carry normalized-line region matches when each line is unambiguous. Ruled tables detected by PyMuPDF contribute supplemental row chunks with ordered cells and row-level regions. Primary native text is preserved; supplemental rows are available for retrieval but not duplicated in the tender requirement-extraction prompt. Detected table rows require human review. OCR and rotated pages retain page-level references; precise OCR word coordinates and image-table cell recognition are not implemented. Word uses document-level references and spreadsheets use worksheet names, not invented physical page numbers.

JSON output carries requirement source references, supplier evidence type, source locators, and available whole-chunk/row regions. The workbook includes both tender and supplier source references. Untrusted document/model strings in matrix cells are exported as literal text rather than spreadsheet formulas; intended status formulas remain formulas. This is a provenance improvement, not an independently validated compliance or table-recognition accuracy claim. Ambiguous or unmatched requirement sources are flagged for review.

### V2 numerical verification checkpoint

`copilot.numeric` uses Decimal arithmetic and an explicit, case-sensitive unit conversion table for supported quantities. It compares explicit scalar minimum/maximum bounds (including strict inequalities), selected capability ranges, scientific notation and absolute tolerances. Numeric results (satisfied, violated, undetermined, not applicable) and the explanation are separate from compliance status in JSON and Excel. For simple scalar bounds only, a literal case-preserving quote with matching parameter words, native-text evidence and no detected qualifications can satisfy the old exact-number coverage guard even when the offered number differs. Contradictions or unresolved numeric constraints block a proposed Compliant status. Existing source, confidence, OCR and form review gates remain in effect. Numeric satisfaction is not proof of the offered configuration or final compliance.

Compound requirements, ambiguous offered bounds, unrecognized units, nominal-plus-tolerance expressions, and unsupported conditions require review. This prototype does not do dimensional algebra, infer material/process compatibility, or infer scope from catalogue options. No real-document end-to-end accuracy is claimed; tests are synthetic and require no model API key.

### V2 evidence scope and conflict review checkpoint

A bounded local lexical scan examines the indexed chunks of each supplier document, independently of hybrid retrieval. Relevant exclusion, optional-item and conditional markers (including section labels) are attached as source-linked review signals. For simple scalar bounds, relevant single-quantity native-text lines that pass and fail the same requirement produce potential-conflict signals. Candidate excerpts outside top-k can be included in the model context. These signals are heuristic, not proof that different configurations or test conditions contradict each other. Scope-sensitive requirements (warranty, delivery, installation, training, testing and similar commitments) cannot receive an unreviewed Compliant result from a document capability alone. A Not found status is explicitly limited to retrieved evidence; it never proves a feature is absent. Review signals, coverage and commitment status appear in JSON and Excel; local scan limits are reported and prevent an unreviewed Compliant result.

The current run treats each uploaded manufacturer file as a separate product alternative. It does **not** yet reconcile a brochure with a separately uploaded quotation for the same configured product, infer document authority, resolve versions, or certify that all relevant evidence was retrieved. These require explicit grouping and independently verified source metadata. No provider calls or private documents are needed for the regression suite.

### V2 interactive evidence review checkpoint

The private web workspace now opens a completed result with product/status filters, search, side-by-side tender and supplier excerpts, numeric outcomes, coverage, commitment notes and conflict signals. On-demand PDF previews are resolved exclusively from stored completed-job references, with bounded rendering and region-level highlighting where available. Non-PDF, unresolved and missing page references do not receive fabricated previews. Source and model text are inserted as literal text. Inspection markers are temporary UI state, not approvals; they do not alter the result or Excel export. Original uploads are not modified by rendering. The existing shared-password access gate applies to both new endpoints, which use no-store responses. This remains a single trusted-user workspace, not multi-tenant access control; never open the private job API to anonymous visitors. A separate Chromium workflow uses generated PDFs and a seeded completed result, without provider calls.

### V2 durable execution checkpoint

The single-worker private web workspace saves extracted requirements and each completed assessment to a per-job SQLite checkpoint. The original uploads and job-scoped provider cache are retained in the same private job directory. Interrupted or partial runs can be explicitly resumed; completed assessments are reused without another model call, while API errors and not-run rows remain retryable. A source-content hash, analysis-code hash, provider/model settings, retrieval settings and OCR language bind checkpoint reuse. Changed inputs or code require a new job. The CLI supports the same mechanism through `--checkpoint PATH`; use identical inputs and settings on subsequent runs. Partial results are explicitly labelled, with completed, total and reused assessment counts; output files are replaced only after generation. Restarted queued/running jobs are marked interrupted rather than automatically restarted. Daily attempt limits include resumes. Retention cleanup is performed on new uploads for inactive jobs older than seven days since their last attempt.

This is not exactly-once provider execution: an interruption between an external response and local commit can repeat that call, although the existing response cache reduces repeat work. Only fully saved requirement extraction is restored; partially extracted requirements may need reprocessing. Run a single server process with one worker and persistent private storage; multiple concurrent CLI invocations against one checkpoint are unsupported. Do not deploy this on ephemeral serverless storage or expose private job endpoints to anonymous users. The synthetic recovery tests do not establish live Gemini quota availability or real-world compliance accuracy.

### V2 durable human review checkpoint

After a complete analysis, the private workspace supports explicit reviewer decisions, corrected offered values, rationale, source references, and confirmation of source inspection. Decisions are stored in a separate SQLite event history tied to a hash of the completed analysis. Revisions require the latest observed revision number; stale writes are rejected. Original verified draft statuses and evidence are never overwritten by review endpoints. The reviewed workbook is separate from the original Excel draft and is generated only after every assessment has a recorded human decision. It retains original and reviewed fields and includes the revision history. Partial, Not found and Needs human review remain outstanding; all-reviewed does not mean all-compliant or customer-approved. Reviewer labels are self-reported under the existing shared workspace password, not authenticated individual identities. History is append-only through this application's review API, not tamper-proof against an administrator with filesystem access. Job files (including the history) remain subject to retention cleanup, currently seven days of inactivity on subsequent uploads; export and archive privately if needed. Review requires persistent storage and a single worker. No customer documents or provider calls are needed for the regression or Chromium tests.

### V2 evaluation safeguards

The offline evaluator now requires unique exact clause alignment (formatting normalization preserves units, case, signs and values), or a manually confirmed mapping to a requirement ID. Duplicate reference matches are ambiguous, not double-counted. Incomplete assessments cannot receive a correct status score. Reports separate reference alignment, completed/scored rows, exact status agreement over all reference rows, agreement among scored rows, compliant disagreements, abstentions, and optional exact citation-reference agreement. Reference files may declare `reference_kind` as `unverified_reference` (default), `supplier_self_assessment`, or `independently_reviewed`; the latter requires source references. The declared reference kind is not independently authenticated by the software. A benchmark result is agreement with the supplied reference, not proof of compliance accuracy. Supply `--product` for multi-product results. Use a private reference file with rows such as:

```json
{
  "reference_kind": "independently_reviewed",
  "rows": [
    {
      "clause": "Travel minimum 25 mm",
      "clause_ref": "1",
      "status": "Compliant",
      "source_reference": "Synthetic example: tender page 1; offer page 2",
      "expected_evidence": {"source_file": "offer.pdf", "page": 2, "quote": "Travel: 110 mm"}
    }
  ]
}
```

For a reviewer-confirmed non-exact alignment, include `req_id` and `mapping_confirmed: true` in the reference row. Do not create benchmark labels by copying the model output; independently review the documents first. Missing annexures, incomplete quotes and unknown configurations must remain unresolved. This checkpoint adds evaluation tooling, not measured results on customer documents.
