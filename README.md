# StockLab

StockLab is the Pathway C implementation of a weekly AAPL simulation. It measures
whether an earnings filter improves a price-only SMA and RSI strategy after
transaction costs. The model extracts evidence from one dated SEC exhibit.
Python verifies citations, applies the trading rules, and simulates fills.

See the [Pathway C submission report](submission.md) for the historical results,
worked decisions and limitations. The companion `submission-replay.zip` includes
the archived evidence and offline reproduction instructions.

## Setup

Install Python 3.12 and [uv](https://docs.astral.sh/uv/getting-started/installation/).
Run from the repository root.

```powershell
uv sync --locked --no-editable
uv run --locked --no-editable stocklab --help
uv run --locked --no-editable pytest
```

The test fixtures are synthetic. The test suite uses a temporary run directory
and mocked HTTP responses, so it can run offline once the dependencies are
installed.

## Prepare inputs

Copy `config/example.toml` to `config/local.toml` and supply the files under
`data/`. Paths are relative to the configuration file.

- Use the daily AAPL regular-session opening and closing prices from an
  authorized source, such as [Nasdaq historical quotes](https://www.nasdaq.com/market-activity/stocks/aapl/historical).
  Normalize to `ticker,session,open,close,currency,price_basis`, with ISO session
  dates, USD values, and `split_only` as the price basis. Preserve the original
  export locally. Supply the actual source URL and retrieval timestamp. Set
  `split_adjustments_verified` after confirming the basis for both price fields.
  The default schedule needs prices from the 2021 warm-up through the opening
  used for the January 2026 liquidation. Dividend-adjusted or total-return
  series are unsuitable for this price-return comparison.
- Download the earnings release exhibits from [Apple's SEC filings](https://www.sec.gov/edgar/browse/?CIK=320193&owner=exclude).
  Use the 8-K Item 2.02 Exhibit 99.1 and record issuer, accession, form, period
  end, filing date, SEC acceptance timestamp, exhibit URL, retrieval timestamp,
  relative file path, and any known publication timestamp. Include the most
  recent release available before the first cutoff. Keep amendments separately.
  Exhibit files are UTF-8 HTML or plain text. The synthetic
  [filing manifest](tests/fixtures/filings.json) shows the required JSON fields.

Keep raw exports and run archives private unless their terms permit sharing.
The repository includes synthetic fixtures for redistribution.

To supply the credential in your ignored `config/local.toml`, add this line
under its existing `[model]` section.

```toml
api_key = "YOUR_OPENAI_API_KEY"
```

StockLab uses the key for API authentication and omits it from archived configs
and logs. Keep the actual key in the ignored local file. When `api_key` is
omitted, StockLab reads the environment variable named by `api_key_env`, which
defaults to `OPENAI_API_KEY` in the example. The example uses an OpenAI-compatible
HTTPS Chat Completions endpoint with a pinned model revision and JSON Schema
output.

## Run and replay an evaluation

Start with `--phase development` to check the workflow on the 2022–2023 period.
For out-of-sample evaluation, freeze the settings before examining the evaluation
period. Use distinct run IDs for each phase and attempt. The commands below use
the configured 2024–2025 test schedule.

```powershell
uv run --locked --no-editable stocklab --config config/local.toml extract --phase test --run-id test-evidence
```

Before evaluating, compare each entry's `decision_support` packet in
`runs/test-evidence/extractions.jsonl` with its archived exhibit. Check the
quoted source rows, quarter dates, reported figures, units, and any basis
notes. Record one approval or rejection per extraction key with the reason.

```powershell
uv run --locked --no-editable stocklab --config config/local.toml review --run-id test-evidence --key YOUR_EXTRACTION_KEY --verdict approved --note "Verified the reported figures, quarter dates, and comparison basis against the exhibit."
uv run --locked --no-editable stocklab --config config/local.toml evaluate --source-run test-evidence --run-id test-score
uv run --locked --no-editable stocklab --config config/local.toml replay --source-run test-score --run-id test-replay
```

Evaluation copies the frozen inputs and reviews into the scoring run. Missing,
rejected, or unreviewed evidence produces an abstention when the earnings rule
applies. Replay uses the archived inputs and evidence, checks their hashes and
the recorded runtime, and compares decisions, fills, outcomes, and metrics.
Evaluation and replay make no model requests. If an opening price is missing,
the run records a paused status. After verifying and replacing the source data,
start a new extraction run with `--reuse-evidence test-evidence` to reuse
matching analyses and reviews, then score it under a new ID.

To run the price-only strategy without contacting a model, use the same price
data and run the baseline command. An empty filing manifest (`[]`) suffices for
this command when exhibits are unavailable.

```powershell
uv run --locked --no-editable stocklab --config config/local.toml baseline --phase test --run-id test-price-baseline
uv run --locked --no-editable stocklab --config config/local.toml replay --source-run test-price-baseline --run-id test-price-replay
```

Each run saves a manifest and status. Scoring also writes decision, fill, and
outcome logs and, on completion, `metrics.json`. The primary metric is filtered
minus baseline compounded net return. Maximum drawdown is measured at
rebalance opens before and after fees. Turnover is the sum of traded value
divided by pre-trade equity at each fill. Trade counts include final
liquidation when a position is open.

## Historical baseline

The local price archive contains 1,258 daily AAPL quotes from January 4, 2021
through January 6, 2026. It uses the regular-session open and close from
[Yahoo Finance](https://finance.yahoo.com/quote/AAPL/history/) because the
Nasdaq historical quotes endpoint returned HTTP 403. The two Yahoo quote
endpoints agreed for every session, and coverage matched the Nasdaq calendar.
Apple's [split history](https://investor.apple.com/investor-relations/faq/default.aspx)
places its latest split before this sample. The original Yahoo responses,
normalized CSV, and hashes are in the local `data/` archive.

| Phase | Weeks | Net return | Maximum drawdown | Fills | Fees |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2022–2023 development | 102 | 20.07% | 16.67% | 24 | $251.98 |
| 2024–2025 test | 104 | 14.08% | 16.38% | 26 | $270.91 |

Each phase starts with $10,000. The years refer to decision cutoffs, and the
test's final liquidation takes place at the January 5, 2026 opening.
Development omits intervals whose outcomes would reach the test period.
The local test run `aapl-test-price-baseline` was reproduced by
`aapl-test-price-replay` using its archived inputs. These are price-only
simulation results. The 2024–2025 interval informed changes to the extraction
contract and the mixed-entry rule, so the final filter comparison is exploratory.

The original and revised-quote runs on the 2024–2025 period recorded 0% for the
earnings-filtered policy. The revised parser improved exact quote matches from
zero to eight of nine exhibits. Independent AI-assisted review approved one
extraction with a mixed stance. These runs precede the reported-comparison
contract below.

### Entry policy comparison

![AAPL simulation results for 2024–2025. The mixed-entry filter returned 14.96% after fees with 20.62% maximum drawdown and 22 fills. The price-only baseline returned 14.08% with 16.38% drawdown and 26 fills. The strict earnings filter had zero return, drawdown, and fills.](docs/figures/aapl-2024-2025-policy-results.svg)

*The mixed-entry filter earned 0.88 percentage points more than the price-only
baseline and had a 4.24 percentage point deeper maximum drawdown. Both earnings
filters used the same nine reviewed SEC exhibits and 104 weekly decision dates.*

## Reviewable earnings comparisons

The model selects exact source rows for reported net sales and diluted EPS. It
can also cite product and geographic sales from the same statement. StockLab
verifies that the rows belong to Apple’s statement of operations and match the
current and prior-year three-month columns. It records the source passages,
quarter-end dates, units, reported values, and calculated percentage changes.
The packet includes all verified product and geographic comparisons, including
declines the model omitted.

The policy treats the evidence as supportive when both headline measures rise
and every tracked product and region is flat or higher. It treats the evidence
as adverse when both headline measures fall and every tracked product and region
is flat or lower. Other combinations are mixed. Incomplete coverage, a
nonpositive comparison base, unequal quarter lengths, or a separately disclosed
adjusted-results reconciliation triggers high uncertainty and blocks new
entries. The packet preserves the applicable accounting or quarter-length
disclosure for review.

The earnings-filtered strategy defaults to supportive evidence for new
entries. To allow reviewed mixed evidence to defer to the price signal, set
`allow_mixed_earnings_entries = true` in the existing `[strategy]` section of
`config/local.toml` before starting an extraction run. Adverse or
high-uncertainty evidence still blocks entries. The filing age limit, review
requirement, price checks, and exit rules apply in both modes. An omitted or
false setting uses the original rule. Compare the modes under distinct
development run IDs.

The local archive covers the 2022–2023 development cutoffs, including the
October 2021 release available at the first cutoff. For model comparisons, use
the same development exhibits, prompt, schema and settings. Compare exact-source
verification, reviewer approval, and eligibility for an entry as separate
counts. Keep model comparison runs separate from the archived 2024–2025
evaluation.

## Method and limitations

The cutoff is 18:00 New York time on the last Nasdaq session of each week.
Filing eligibility uses the close of the first trading session after the later
of the SEC filing and acceptance dates, or the documented publication time
when it is later. This proxy can delay evidence relative to its public release.
The date when a copy was downloaded establishes provenance for that copy.

The price-only and filtered policies start in cash and use the same price exit.
The earnings rule gates new long entries. Fills occur at the next regular open,
with 10 basis points per side by default, zero cash yield, and no dividends.
The simulation excludes slippage and intraday drawdown. It studies one stock
and a limited set of earnings releases. Citation matching checks the supplied
text. The final archives record offline source checks of figures and their
accounting and period context, with no named human reviewer. Model training
exposure to subsequent events remains a source of possible look-ahead bias.
