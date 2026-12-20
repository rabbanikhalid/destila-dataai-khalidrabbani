# Destila factory supply chain intelligence

## Setup expected by the assessment

Use Python 3.11 or newer. The assessment's one Python setup command is:

    python -m pip install -r requirements.txt

Copy .env.example to .env and set OLLAMA_HOST, OLLAMA_API_KEY, DESTILA_MODEL, and DESTILA_DATA as supplied by the evaluator. LLM_PROVIDER=ollama is the default. .env and data/ are private and ignored by Git. OpenRouter is available for development with LLM_PROVIDER=openrouter, OPENROUTER_API_KEY, and OPENROUTER_MODEL; the evaluator path remains Ollama.

Initialize the database and graph export:

    python ingest.py data

Or pass the evaluator's data folder: python ingest.py <folder>. Ingestion hashes files, skips unchanged content and processes only new/changed input files transactionally. SQLite is canonical. graph.json is a derived NetworkX export regenerated after ingest; this export rebuild does not reparse unchanged files. Re-running the same folder is idempotent. If no database exists, ask.py can initialize it using DESTILA_DATA.

Run one question as the assessment does:

    python ask.py "Who is the buyer and supplier on PO-5054?"

Output JSON includes answer, sources, tool_calls, elapsed seconds, tokens, and actual api_requests.

## Frontend

Install Node.js 18 or newer. From the project root, start the API:

    python api.py

Then in another terminal:

    Set-Location frontend
    npm ci
    npm run dev

Open http://127.0.0.1:5173. The React/Cytoscape explorer delegates reasoning to ask.py and the Python tools. It displays a bounded query path, opens original CSV rows/message lines/document passages, and includes the saved evaluation results. UI questions use at most four provider requests by default (DESTILA_UI_MAX_API_REQUESTS, maximum eight).

## Tools and graph boundary

The LLM has nine focused tools: lookup_po, order_material_path, production_blockers, count_unreceived_pos, supplier_delivery_stats, january_plan_exposure, person_open_pos, search_evidence, and book_guidance. Python performs joins, date filters, counts, lead-time quantiles and exposure calculations. The model selects tools and explains sourced output. Evidence and message assertions remain distinct. Large buyer PO lists are paginated for the model; direct Python calls retain full results. Search and book limits are bounded.

SQLite (factorykg/schema.sql) is canonical. NetworkX is a rebuildable projection. See PHASE1_SCHEMA.md for entity keys, claim/provenance shape, valid/observed time, duplicate handling, and deliberate scope limits. Assessment reference date: 2026-12-15.

## Evaluation

Run the deterministic 35-question evaluation, the original 12-question audit, and Python tests:

    python evals/run_eval.py
    python evals/audit_sample_questions.py
    python -m pytest -q --junitxml=submission_template/03_evals/python_test_results.xml

The existing 35-case result set reports 35/35 deterministic checks passed. The saved baseline comparison is 84.9% graph-tools vs 31.2% plain-text gold source-file recall over 31 source-backed cases (top five lexical records). This is retrieval recall, not LLM answer accuracy.

For a reproducible same-model comparison, use the paired runner. It defaults to one case and two actual requests, using the configured model with graph-tool output and plain-text top-five context:

    python evals/compare_retrieval_llm.py --case KG-01 --max-api-requests 2

The runner records both answers, sources, tokens and time for human review; it does not auto-score answer accuracy. With OpenRouter's openrouter/free router, it pins the second arm to the actual model ID returned by the first response; if no backend ID is returned, it records the incomplete pair and sends no second call. For a strict controlled comparison, set OPENROUTER_MODEL to a fixed model slug. A separate four-question OpenRouter batch exists in evals/run_live_openrouter.py with a hard eight-request cap. Do not run it unless that quota use is intended.

## Submission contents

The hand-in template is submission_template/. Fill in the personal details, repository/video links and AI usage transcript required by its files. Do not include .env, data/, factorykg.sqlite3, or private credentials in a public repository or code archive.
