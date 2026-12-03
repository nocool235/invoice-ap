# Invoice Desk: from invoice PDF to a reasoned decision

A working accounts-payable pipeline for case study PS-1. You give it a vendor invoice PDF (digital or scanned). It extracts the fields, validates them, matches the invoice to a purchase order, applies procurement controls, and returns **APPROVE**, **HOLD FOR REVIEW** or **REJECT**, with every intermediate step visible and an explanation in plain English.

## Design principle: AI reads, rules decide

| Claude does | Python rules do |
|---|---|
| Read the PDF, including scanned images, into a strict schema with per-field confidence | Every approve, hold or reject outcome |
| Suggest the most likely PO when the invoice cites none | Verify that suggestion (right vendor, open PO, amount fits) |
| Turn the rule results into a paragraph a clerk can read | Arithmetic, tolerances, duplicate detection, vendor master |

Decisions are therefore **repeatable and auditable**: the same input always produces the same decision, and each one traces to named rules with real numbers. When anything is uncertain (an inferred PO, low confidence, a possible duplicate), the default is **HOLD**, never auto-approve. The model can't approve anything: its PO suggestion is re-checked by rules, and the explanation prompt only sees the rule results.

## Run it locally

```bash
cd invoice-ap
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env            # macOS/Linux: cp; then paste GEMINI_API_KEY (or ANTHROPIC_API_KEY) into .env
python scripts/generate_data.py   # builds the CSVs and 6 sample invoice PDFs
uvicorn app.main:app --port 8000
```

Open http://localhost:8000.

- `python -m pytest -q` runs 54 tests: the rules engine, an end-to-end offline run, and the AI path with a stubbed model.
- `python scripts/run_samples.py` resets the demo data, runs all 6 samples, and prints a results table. Add `--offline` to force offline mode.

**Which AI?** Set `GEMINI_API_KEY` to use Google Gemini (model via `GEMINI_MODEL`, default `gemini-3.5-flash-lite`), or `ANTHROPIC_API_KEY` to use Claude. If both are set, Gemini wins unless `LLM_PROVIDER=anthropic`.

**No API key?** The app still runs. Text PDFs are read with pypdf and regex; scanned PDFs are read with local OCR (RapidOCR, no system install) and regex, and always held for a human to verify. The badge in the top bar shows which mode you're in.

**AI output is checked against the page.** With AI on, the key fields the model returns (invoice number, GSTIN, PO, total, currency, date) must appear in the PDF's own text: the text layer, or OCR text for scans. Anything that doesn't is held as a possible misread or invention (`cross_check`).

**Invoice dates are generated relative to today**, so if you demo months after generating, re-run `generate_data.py` to stay inside the 365-day rule.

## Architecture

```
            PDF (upload or sample)
                     │
 ┌───────────────────▼────────────────────┐
 │ 1 EXTRACT   Claude Opus 5.5 reads the  │  base64 PDF document block →
 │             PDF → InvoiceExtraction    │  structured output (Pydantic),
 │             (pypdf+regex if offline)   │  per-field confidence, fields_not_found
 ├────────────────────────────────────────┤
 │ 2 VALIDATE  critical/optional fields,  │  qty×price = line, Σ lines = subtotal,
 │             arithmetic, date, currency,│  subtotal + tax = total (±₹1),
 │             confidence                 │  not future, ≤ 365 days old
 ├────────────────────────────────────────┤
 │ 3 MATCH PO  exact PO number ──► found  │
 │             else vendor's open POs ──► │  Claude suggests one (keyword heuristic
 │             suggestion ──► RULES VERIFY│  offline) → vendor, balance, confidence
 │             = "inferred" or "none"     │  checks must all pass
 ├────────────────────────────────────────┤
 │ 4 RULES     approved vendor (fuzzy),   │  difflib ≥ 0.85 on legal-suffix-stripped
 │             GSTIN, PO vendor/open,     │  names; PO balance after prior invoices
 │             PO balance ±2%, duplicates │  (split PO); exact / normalized dup
 ├────────────────────────────────────────┤
 │ 5 DECIDE    worst effect wins:         │  reject > hold > approve
 │             reject ▸ hold ▸ approve    │  Claude writes the explanation from
 │             + explanation + next steps │  rule results only; approve draws down PO
 └───────────────────┬────────────────────┘
                     ▼
     SQLite: runs, stages, ledger, POs  ──►  SSE live view + dashboard
```

Every rule returns the same shape: `{label, status, effect: none|hold|reject, detail}`. `decide()` is a few lines that look only at `effect`, so adding a rule never touches the decision logic.

| Path | What it is |
|---|---|
| `app/pipeline/extract.py` | Claude extraction prompt and the offline regex fallback |
| `app/pipeline/validate.py` | Completeness, arithmetic, date, currency, confidence |
| `app/pipeline/match.py` | Exact match → AI suggestion → rule verification |
| `app/pipeline/rules.py` | Vendor master, GSTIN, PO controls, duplicates |
| `app/pipeline/decide.py` | Decision aggregation, explanations, next steps |
| `app/pipeline/runner.py` | Stage orchestration, timing, persistence, SSE events |
| `app/config.py` | **Every threshold lives here** |
| `app/main.py` | FastAPI routes; `static/` is the UI (plain HTML/CSS/JS, no build step) |
| `data/` | `approved_vendors.csv`, `purchase_orders.csv`, `invoice_history.csv`, `invoices/*.pdf` |

## Assumptions

Each of these is a judgment call, written down so it can be challenged.

1. **Currency is INR.** Every PO is in INR, so a non-INR invoice is held (exchange rate unknown).
2. **Rounding tolerance is ₹1** on every arithmetic check.
3. **PO tolerance is 2%.** An invoice may exceed the PO's remaining balance by up to 2% and still pass (the overage is noted). Above that it is **held, not rejected**, because the buyer may legitimately amend the PO.
4. **Split POs are normal.** The balance check uses the PO's *remaining* balance after earlier approved invoices, and the detail shows that billing history.
5. **Only approved invoices draw down a PO.** Held invoices reserve nothing until a human releases them (that release flow is out of scope).
6. **Vendor, invoice number and total are critical.** If any is missing → REJECT, since you can't safely pay or de-duplicate without them. A missing date, currency, subtotal or line items → HOLD.
7. **Totals that don't reconcile → REJECT.** The vendor must reissue; we never pay a "corrected" amount we calculated ourselves.
8. **Unknown vendors are REJECTED, not held.** An unapproved payee is a fraud control, and the fix is vendor onboarding, not AP review.
9. **Vendor matching is fuzzy.** Legal suffixes are stripped (Pvt, Ltd, LLP, Corp…) and difflib similarity must be ≥ 0.85, so "Acme Corp" = "ACME Corporation".
10. **GSTIN mismatch with the vendor master → HOLD** (possible impersonation or changed bank details).
11. **Duplicates.** Same vendor and same invoice number (case-insensitive) → REJECT. Same number after normalizing (spaces, dashes, slashes, case), or same amount and date under a different number → HOLD. Previously *rejected* invoices are excluded, so a corrected resubmission isn't blocked. A *held* invoice resubmitted under the same number replaces the held copy (marked `superseded`) and is evaluated afresh, e.g. after the PO is amended; held copies still count against any other number.
12. **Inferred PO matches are always held** for confirmation, even when every number fits.
13. **Extraction confidence below 0.85** on any field that was found → HOLD.
14. **Invoice dates** must not be in the future or more than 365 days old; otherwise HOLD.
15. **One invoice per PDF.**
16. Claude calls use server-side refusal fallbacks (`fallbacks: "default"`). Any API failure falls back to the offline extractor (text PDFs) or to HOLD (scans). The app never crashes for lack of a key.

## The six sample invoices: why these edge cases

| File | Layout | Scenario | Expected |
|---|---|---|---|
| `happy_path.pdf` | Classic, CGST/SGST split | Clean invoice, exact PO-2041, ₹1,41,600 against ₹1,50,000 | **APPROVE** |
| `split_po_part3.pdf` | Logistics, IGST, "Purchase Order Ref" | 3rd invoice on PO-2043 (₹3,00,000 PO, ₹1,90,000 already billed). ₹1,23,900 vs ₹1,10,000 left = +12.6% | **HOLD** |
| `near_duplicate.pdf` | Modern, "Bill No." | `INV1042` when `INV-1042` (same amount) was already paid | **HOLD** |
| `scanned_no_po.pdf` | Image-only, rotated, noisy | No text layer, no PO. Claude reads the scan and suggests PO-2045 (boxes) over PO-2046 (tape); rules verify it | **HOLD** |
| `bad_math.pdf` | Boxed services invoice | Lines sum to ₹1,85,500 but the subtotal says ₹1,95,500 | **REJECT** |
| `unknown_vendor.pdf` | Modern, red accent | Orion Trading Co., not in vendor master, cites a non-existent PO | **REJECT** |
| `credit_note.pdf` | Classic, titled "Credit Note" | Sharma credits ₹40,120 for returned chairs. A credit is never payable, and it doesn't draw on the PO | **HOLD** |
| `gstin_mismatch.pdf` | Boxed services invoice | Deccan's GSTIN is off by one character and the bank account has "changed" (classic invoice fraud) | **HOLD** |
| `multi_page.pdf` | Two pages | Nimbus Cloud, 30 line items; the totals are only on page 2 | **APPROVE** |
| `discount_roundoff.pdf` | Classic, blue accent | Ganga, 5% discount before tax and a ₹0.15 round-off: subtotal − discount + tax + round-off = total | **APPROVE** |
| `wrong_vendor_po.pdf` | Modern | Bluepeak quotes PO-2045, which belongs to Ganga Packaging | **HOLD** |

Each one reflects a real AP failure mode: overbilling hidden across split invoices, duplicate payment through formatting drift, documents without machine text or a PO, vendor arithmetic errors, and payee fraud.

## Demo script (about 5 minutes)

Before you start, click **Reset demo data** (top right). Keep the PDF pane visible on the right.

1. **`happy_path.pdf` → Approved.** "Here's the clean path. Extraction pulls every field with confidence. Validation multiplies out each line and reconciles to the total. The PO number matches PO-2041 exactly. Vendor, GSTIN, balance and duplicate checks all pass. Approval draws the PO down from ₹1,50,000 to ₹8,400; you can see that in the stamp card."
2. **`split_po_part3.pdf` → On hold.** "This vendor has already billed this PO twice. On its own, ₹1,23,900 looks fine against a ₹3 lakh PO. But only ₹1,10,000 is left, so it's 12.6% over against a 2% tolerance. It's held rather than rejected, because the buyer may want to amend the PO."
3. **`near_duplicate.pdf` → On hold.** "INV1042 vs INV-1042. Same vendor, same amount, different punctuation. That's how duplicate payments slip through. Normalized numbers match, so it's held, not rejected: it *might* be a distinct bill."
4. **`scanned_no_po.pdf` → On hold.** "No text layer at all, and no PO. Claude reads the image. The vendor has two open POs; Claude suggests PO-2045 because the line items are corrugated boxes. Then the rules verify that suggestion against vendor and balance. An inferred match never auto-approves." *(Needs the API key; offline it holds with 'needs AI extraction'.)*
5. **`bad_math.pdf` → Rejected.** "Every line multiplies correctly, but they add up to ₹1,85,500 and the invoice says ₹1,95,500. We don't quietly pay the corrected number; it goes back to the vendor."
6. **`unknown_vendor.pdf` → Rejected.** "Not in the vendor master. The closest match is well below 0.85. Unapproved payees are rejected outright."
7. **Bonus: run `happy_path.pdf` again → Rejected** as an exact duplicate of the invoice approved in step 1. Then open **Dashboard** (history, filters, auto-approval rate; click any row to reopen its run) and **Purchase orders** (PO-2041 now 94% consumed).

Talking point: "Claude is good at reading messy documents. I don't want a model making payment decisions, so it never does. Every decision traces to a named rule with a number, and the explanation is written only from those rule results."

## What I'd build next

Human release and override for held invoices (with a reason code), so held amounts reserve PO balance. Three-way match against goods receipts. An email inbox listener. Vendor-specific extraction memory. Bank-detail change detection.

## Deploying (Railway)

The repo includes a `Dockerfile` and `railway.json`, so it can be hosted anywhere that runs Docker. These steps use Railway.

1. Push the code to GitHub. In Railway, choose **New Project → Deploy from GitHub repo** and pick this repo. Railway finds the Dockerfile on its own.
2. **Add a Volume** to the service and mount it at `/data`. The database and uploaded PDFs are kept there, so they survive redeploys.
3. In **Variables**, set:
   - `GEMINI_API_KEY`: your key.
   - `APP_PASSWORD`: a shared password. The browser asks for it, and any username works. Without it, anyone with the URL can spend your AI credits or reset the data.
   - `DB_PATH=/data/app.db`
   - `UPLOAD_DIR=/data/uploads`
4. Under **Settings → Networking**, choose **Generate Domain** and open it.

Notes:
- Run a single instance only. Live run updates are held in memory, and the database is SQLite.
- Plan for about 1 GB of RAM, because local OCR of a scanned PDF briefly peaks near 600 MB (the app alone uses about 120 MB).
- On a machine with less than 1 GB (for example Render's free 512 MB plan), OCR switches to a low-memory mode: 150 DPI, page images up to 1200 px, one thread. That peaks around 360 MB and reads the samples just as well. Under about 480 MB, OCR turns off so it can't crash the server. `OCR_ENABLED=1/0` and `OCR_LOW_MEMORY=1/0` override this.
- The deploy log prints one `Startup:` line saying whether the AI and OCR are on.
- The first build takes a few minutes, mostly to install the OCR packages.
