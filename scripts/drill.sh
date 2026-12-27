#!/usr/bin/env bash
# Breaks four things on purpose, in a small invented chain of its own, and checks what ARCHITECTURE.md
# promises for each. At the end the stock must be what there truly was. Needs no Docker and touches no
# other chain.
set -euo pipefail
cd "$(dirname "$0")/.."

AXD_DATA_DIR=$(mktemp -d)
export AXD_DATA_DIR
# The small chain is half a year old, too young for the usual year of history.
export AXD_DAYS_BEFORE_FIRST_SNAPSHOT=56
export AXD_AX=replay AXD_CLOCK=simulated AXD_CARRIER_URL="" AXD_MLFLOW_TRACKING_URI="" AXD_LAKE="" \
    AXD_LAKE_ACCOUNT=""
trap 'rm -rf "$AXD_DATA_DIR"' EXIT
trap 'exit 130' INT TERM

axd() { uv run --quiet axd "$@" 2>&1; }

# expect WHAT PATTERN COMMAND... runs the command and wants the pattern in what it prints, which stays
# in $output.
output=""
expect() {
    local what=$1 pattern=$2
    shift 2
    printf '  %s ... ' "$what"
    output=$("$@") || true
    if ! grep -Eq -- "$pattern" <<< "$output"; then
        echo "FAILED"
        printf '%s\n' "$output" | tail -n 12
        exit 1
    fi
    echo "ok"
}

a_day_passes() { axd sim advance "$@" > /dev/null; }

why_it_was_read_whole() {
    local last
    last=$(find "$AXD_DATA_DIR/lake/ax" -name manifest.json | sort | tail -n 1)
    grep '"reason": "' "$last"
}

# Kills the night and all it has started, once some tables are of tonight and the others are not.
the_power_fails() {
    local log="$AXD_DATA_DIR/dbt/build/dbt.log"
    rm -f "$log"
    set -m # the night becomes the head of a group of its own
    uv run --quiet axd night --job nightly > /dev/null 2>&1 &
    local night=$!
    set +m
    until grep -qs 'model main.int_sale_versions"' "$log"; do
        if ! kill -0 "$night" 2> /dev/null; then
            echo "  the night was over before the power could fail"
            exit 1
        fi
        sleep 0.1
    done
    kill -KILL -- "-$night"
    wait "$night" 2> /dev/null || true
}

echo "This takes about three minutes."
axd sim build --size tiny > /dev/null
expect "a week begins: landing, warehouse, dataset, forecast" "^done" axd night

echo "The carrier does not answer"
a_day_passes --fault carrier-down
expect "the night goes on with the shipments known before" "^done" axd night
expect "somebody is told" "warning the carrier's shipments are landed \(logistics\)" axd incidents list

echo "SQL Server has lost its record of changes"
a_day_passes --fault lost-changes
expect "the night is landed" "^done" axd night --job landing
expect "tables were read whole, and it says why" "SQL Server remembers changes after" why_it_was_read_whole

echo "The power fails while the warehouse is being built"
a_day_passes
the_power_fails
expect "the platform knows that its tables are of two nights" "built +not to its end" axd status
expect "nothing can be published from them" "was not built to its end" axd night --job publish
expect "the next run finishes the night, and then it can" "^done" axd night --job monday
expect "no trouble is left" "^no open incidents" axd incidents list

echo "A till statement is posted twice in AX"
a_day_passes --fault double-posting
expect "the checks stop the night" "critical checks failed: .*till_sales_match_the_ledger" \
    axd night --job monday
expect "somebody owns it" "CRITICAL till_sales_match_the_ledger \(demand_data\)" axd incidents list
expect "nothing new was published" "dataset published +2026-03-02" axd status
expect "two nights later AX has reversed it" "done$" axd sim play --nights 2 --build-nightly
expect "the incidents have ended by themselves" "^no open incidents" axd incidents list

echo "After all that"
expect "every landed and published file is as it was written" "published files are as they were" axd verify
expect "the stock of every day older than a week is what there was" \
    "^stock: ([0-9,]+) of \1 item-days older than a week are right" axd sim judge
expect "every sale is on the day it was made" "^sales: 0 of " echo "$output"
grep -E "^(stock: .* older|sales)" <<< "$output"
