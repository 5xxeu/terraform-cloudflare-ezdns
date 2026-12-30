#!/usr/bin/env bash
# End-to-end test against a real Cloudflare zone: creates records of 20 of the 21 types
# under a label of this run, checks updates, import and names in
# Unicode, an upgrade from the previous release, the migration of the keys of 2.x, the
# path of a configuration on provider v4, and deletes everything at the end.
#
# Requires CLOUDFLARE_API_TOKEN (DNS Edit on the zone), E2E_ZONE_ID and E2E_ZONE_NAME.
# The path of provider v4 runs on the minimum Terraform of 3.0: E2E_TERRAFORM_1_9 is
# the path of a Terraform 1.9.0 binary (the rest runs on the terraform of PATH).
set -euo pipefail

: "${CLOUDFLARE_API_TOKEN:?}" "${E2E_ZONE_ID:?}" "${E2E_ZONE_NAME:?}"
cd "$(dirname "$0")"
E2E_DIR=$(pwd)
LABEL="${E2E_LABEL:-e2e-$(date +%s)}"
export CLOUDFLARE_API_TOKEN E2E_ZONE_ID
export TF_VAR_zone_id="$E2E_ZONE_ID" TF_VAR_zone_name="$E2E_ZONE_NAME" TF_VAR_prefix="$LABEL"
export TF_IN_AUTOMATION=1 TF_INPUT=0

# The names of the zone and the records are public, so diagnostics (log tails, diffs of
# record keys) go through mask: it replaces the zone name, in any case, with <zone>
mask() { ZONE="${E2E_ZONE_NAME%.}" perl -pe 's/\Q$ENV{ZONE}\E/<zone>/gi'; }
fail() {
    printf 'FAIL: %s\n' "$*" | mask >&2
    exit 1
}
pass() { echo "ok - $*"; }
# The path of provider v4 runs on the pinned Terraform 1.9.0, the rest on PATH. The
# errors of Terraform go through mask wherever stderr goes (the run log, or a log file
# of the caller); stdout stays as it is, and the exit status is the one of Terraform
# (pipefail, mask exits 0)
tf() {
    local bin=terraform
    [ "$1" != v4path ] || bin=$E2E_TERRAFORM_1_9
    { "$bin" -chdir="${E2E_DIR}/$1" "${@:2}" 2>&1 1>&3 3>&- | mask >&2; } 3>&1
}
# How many of the record_names of a configuration are fully qualified, as "N of M"
# (the names themselves are not printed)
qualified_names() {
    tf "$1" output -json record_names | jq -r --arg zone "${E2E_ZONE_NAME%.}" \
        '($zone | ascii_downcase) as $zone | "\([.[] | ascii_downcase | rtrimstr(".") | select(. == $zone or endswith("." + $zone))] | length) of \(length)"'
}

# Deletes the records of this run. A failed destroy or sweep fails the run, also when
# all checks passed, and keeps the state files, so the records can still be destroyed
# (otherwise sweep.sh --stale at the start of a later run deletes them)
cleanup() {
    local rc=$? cleaned=1 dir
    set +e
    for dir in v4path migrate upgrade idna v5; do
        [ -f "${E2E_DIR}/${dir}/terraform.tfstate" ] || continue
        if ! tf "$dir" destroy -auto-approve -no-color >"${E2E_DIR}/destroy.log" 2>&1; then
            echo "FAIL: destroy of ${dir}: $(tail -20 "${E2E_DIR}/destroy.log")" | mask >&2
            cleaned=0
        fi
    done
    if ! "${E2E_DIR}/sweep.sh" "$LABEL"; then
        echo "FAIL: sweep of the records of ${LABEL}" >&2
        cleaned=0
    fi
    if [ "$cleaned" = 1 ]; then
        rm -rf "${E2E_DIR}/.upgrade-from" "${E2E_DIR}/.migrate-from" "${E2E_DIR}/.v4path-from" "${E2E_DIR}"/*/source_override.tf "${E2E_DIR}"/*/versions_override.tf "${E2E_DIR}"/*/dns_migration.tf
        rm -rf "${E2E_DIR}"/*/terraform.tfstate* "${E2E_DIR}"/*/tfplan "${E2E_DIR}"/ids* "${E2E_DIR}/tfplan.json"
    else
        echo "Records of ${LABEL} may be left in the zone, the state files are kept" >&2
        [ "$rc" != 0 ] || rc=1
    fi
    exit "$rc"
}
# A tag on HEAD is this release, so compare with the release before it.
upgrade_from=${E2E_UPGRADE_FROM:-}
if [ -n "$upgrade_from" ]; then
    git show-ref --verify --quiet "refs/tags/${upgrade_from}" || fail "E2E_UPGRADE_FROM must name an available tag"
else
    head_commit=$(git rev-parse HEAD)
    while read -r tag; do
        [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || continue
        tag_commit=$(git rev-parse "refs/tags/${tag}^{commit}")
        [ "$tag_commit" != "$head_commit" ] || continue
        if git merge-base --is-ancestor "$tag_commit" HEAD; then
            upgrade_from=$tag
            break
        fi
    done < <(git tag --merged HEAD --sort=-version:refname)
    [ -n "$upgrade_from" ] || fail "no previous vX.Y.Z ancestor tag available, fetch full history and tags or set E2E_UPGRADE_FROM"
fi
# The migration of the keys of 2.x (docs/upgrading.md) starts from the last 2.x release
migrate_from=${E2E_MIGRATE_FROM:-v2.22.0}
git show-ref --verify --quiet "refs/tags/${migrate_from}" || fail "E2E_MIGRATE_FROM must name an available tag"
# The binary of the path of provider v4 must really be 1.9.0, or the scenario would
# not check the minimum version
: "${E2E_TERRAFORM_1_9:?path of a Terraform 1.9.0 binary}"
[ "$("$E2E_TERRAFORM_1_9" version | head -n 1)" = "Terraform v1.9.0" ] || fail "E2E_TERRAFORM_1_9 is not Terraform 1.9.0"
trap cleanup EXIT

# Prints how many resources a saved plan creates, deletes, updates, imports and moves
plan_summary() {
    # A failed plan must not summarize a stale tfplan.
    local rc=0
    tf "$1" plan -no-color -out=tfplan "${@:2}" >"${E2E_DIR}/plan.log" 2>&1 || rc=$?
    if [ "$rc" -ne 0 ]; then
        tail -40 "${E2E_DIR}/plan.log" | mask >&2
        return "$rc"
    fi
    tf "$1" show -json tfplan | jq -r '
        [.resource_changes[]? | select(.mode == "managed")] as $rc |
        "create=\([$rc[] | select(.change.actions | index("create"))] | length) " +
        "delete=\([$rc[] | select(.change.actions | index("delete"))] | length) " +
        "update=\([$rc[] | select(.change.actions == ["update"])] | length) " +
        "import=\([$rc[] | select(.change.importing)] | length) " +
        "move=\([$rc[] | select(.previous_address and .previous_address != .address)] | length)"'
}

# Prints "<record key> <Cloudflare record ID>" for the records in the state, sorted by key.
# Only the resources under .values: the checks of a resource with a precondition list
# its address too, without an index or values
record_ids() {
    tf "$1" show -json | jq -r '
        [.values | .. | objects | select(.mode? == "managed" and (.type? == "cloudflare_dns_record" or .type? == "cloudflare_record"))]
        | map("\(.index) \(.values.id)") | sort[]'
}

# Fails unless two lists of record IDs are the same: no record was recreated. With a
# state_migration map (JSON), the keys of the first list are its old keys
assert_same_ids() {
    local before=$2
    [ -s "$2" ] || fail "$1: no records in the state"
    if [ -n "${4:-}" ]; then
        before="${E2E_DIR}/ids-${1}-mapped.txt"
        jq -R -s -r --slurpfile migration "$4" '
            [split("\n")[] | select(length > 0) | capture("^(?<key>.*) (?<id>[^ ]+)$") |
                "\($migration[0][.key] // .key) \(.id)"] | sort[]' "$2" >"$before"
    fi
    diff -u "$before" "$3" >"${E2E_DIR}/ids.diff" || fail "$1: record IDs differ: $(head -40 "${E2E_DIR}/ids.diff")"
}

# Fails when the plan has any change: the provider would show a perpetual diff
assert_no_changes() {
    local rc=0
    tf "$1" plan -no-color -detailed-exitcode "${@:2}" >"${E2E_DIR}/plan.log" || rc=$?
    [ "$rc" -eq 0 ] || fail "$1: expected no changes, plan exit code $rc: $(grep -E '^  #|~ |\+ |- ' "${E2E_DIR}/plan.log" | head -40)"
}

echo "Label: ${LABEL}"
"${E2E_DIR}/sweep.sh" --stale

for dir in v5 import idna; do tf "$dir" init -no-color >/dev/null; done

api="https://api.cloudflare.com/client/v4/zones/${E2E_ZONE_ID}/dns_records"
guard="$(git rev-parse --show-toplevel)/tools/plan-guard.py"
# plan-guard --unmanaged on the saved plan of a configuration: sets guard_rc to its exit
# code and listed to the IDs it lists, sorted (names are public, so only IDs). The
# other checks are turned off (the plans delete records on purpose), so the exit code
# is that of --unmanaged
guard_unmanaged() {
    guard_rc=0
    tf "$1" show -json tfplan >"${E2E_DIR}/tfplan.json"
    python3 "$guard" "${E2E_DIR}/tfplan.json" --allow '*' --allow-proxy-disable \
        --unmanaged unmanaged_records --unmanaged presumed_previous_records --unmanaged matched_records \
        >/dev/null 2>"${E2E_DIR}/guard.log" || guard_rc=$?
    listed=$(grep -oE '\([0-9a-f]{32}\)$' "${E2E_DIR}/guard.log" | tr -d '()' | sort | tr '\n' ' ' | sed 's/ $//' || true)
}

# Before the records exist, a record added by hand on the name and type of records that
# the plan creates is taken as an old value by the report (the module cannot see the
# state), so unmanaged_policy = "error" lets the plan through; plan-guard --unmanaged
# compares with the state and lists it
hand_id=$(curl -fsS -X POST -H "Authorization: Bearer ${CLOUDFLARE_API_TOKEN}" -H "Content-Type: application/json" "$api" \
    -d "$(jq -n --arg name "${LABEL}.${E2E_ZONE_NAME}" '{type: "A", name: $name, content: "192.0.2.99", ttl: 300, comment: "ezdns-e2e"}')" | jq -r .result.id)
if [ -z "$hand_id" ] || [ "$hand_id" = null ]; then fail "could not create the record added by hand"; fi
tf v5 plan -no-color -out=tfplan -var report_unmanaged=true -var unmanaged_policy=error >"${E2E_DIR}/plan.log" 2>&1 ||
    fail "first plan with a record added by hand: $(grep -E 'Error' "${E2E_DIR}/plan.log" | head -20)"
guard_unmanaged v5
if [ "$guard_rc" != 1 ] || [ "$listed" != "$hand_id" ]; then
    fail "plan-guard --unmanaged: expected exit 1 and ${hand_id}, got ${guard_rc} '${listed}'"
fi
curl -fsS -X DELETE -H "Authorization: Bearer ${CLOUDFLARE_API_TOKEN}" "${api}/${hand_id}" >/dev/null || fail "could not delete the record added by hand"
pass "plan-guard --unmanaged lists a record added by hand next to new records, which the report takes as an old value"

# Scenario 1: create the records of the fixture, then check there is no drift. The
# records of one apply are created in parallel, and Cloudflare accepts a DS record only
# once the NS record of its name exists (error 9210): the DS comes in a second apply
tf v5 apply -auto-approve -no-color -var with_ds=false >"${E2E_DIR}/apply.log" || fail "apply: $(tail -40 "${E2E_DIR}/apply.log")"
summary=$(plan_summary v5)
[ "$summary" = "create=1 delete=0 update=0 import=0 move=0" ] || fail "DS after its NS: ${summary}"
tf v5 apply -auto-approve -no-color tfplan >"${E2E_DIR}/apply.log" || fail "apply of the DS record: $(tail -40 "${E2E_DIR}/apply.log")"
count=$(tf v5 state list | grep -c 'cloudflare_dns_record.record\[')
pass "created ${count} records of 20 of the 21 types in the fixture, the DS after its NS"
assert_no_changes v5
pass "no drift after apply"
names=$(qualified_names v5)
[ "${names% of *}" = "${names#* of }" ] || fail "v5: record_names are not all fully qualified (${names})"
pass "v5: record_names fully qualified (${names})"
# The TTL default of the group wins over default_ttl (300)
ttls=$(tf v5 show -json | jq -r '[.values | .. | objects | select(.mode? == "managed" and .type? == "cloudflare_dns_record") | .values | select(.name | startswith("grp.")) | .ttl] | "\(length) \(unique | join(","))"')
[ "$ttls" = "2 600" ] || fail "record_groups: expected 2 records with the group TTL 600, got ${ttls}"
pass "record_groups: records of a group created with the TTL default of the group"

# While values change, the records with the old values are in the state, not
# unmanaged: the report lets the update through, also with unmanaged_policy = "error"
# (limited to the label of this run with owned_names, since the zone has records of
# other runs and tools)
tf v5 plan -no-color -out=tfplan -var a_value=192.0.2.20 -var txt_value=rotation=2 -var report_unmanaged=true -var unmanaged_policy=error >"${E2E_DIR}/plan.log" 2>&1 ||
    fail "plan of new values with unmanaged_policy = error: $(grep -E 'Error' "${E2E_DIR}/plan.log" | head -20)"
reported=$(tf v5 show -json tfplan | jq -r '.planned_values.outputs.unmanaged_records.value | length')
[ "$reported" = 0 ] || fail "report_unmanaged lists ${reported} records of the module while their values change"
pass "unmanaged_policy = error: no record of the module reported while values change"
guard_unmanaged v5
[ "$guard_rc" = 0 ] || fail "plan-guard --unmanaged fails while values change (exit ${guard_rc}): ${listed}"
pass "plan-guard --unmanaged: the old values of changed records are in the state"

# Changing a value without a key replaces the record, with a key updates it in place
summary=$(plan_summary v5 -var a_value=192.0.2.20 -var txt_value=rotation=2)
[ "$summary" = "create=1 delete=1 update=1 import=0 move=0" ] || fail "value changes: ${summary}"
tf v5 apply -auto-approve -no-color tfplan >/dev/null
assert_no_changes v5 -var a_value=192.0.2.20 -var txt_value=rotation=2
pass "value change: record without key replaced, record with key updated in place"
record_ids v5 >"${E2E_DIR}/ids-v5.txt"

# The report of unmanaged records lists a record created outside the module, and none
# of the records of the module. Only records of this run are compared, since the zone
# has records of other tools. The stray record is deleted by sweep.sh (same comment
# and label)
stray_id=$(curl -fsS -X POST -H "Authorization: Bearer ${CLOUDFLARE_API_TOKEN}" -H "Content-Type: application/json" "$api" \
    -d "$(jq -n --arg name "stray.${LABEL}.${E2E_ZONE_NAME}" '{type: "TXT", name: $name, content: "\"ezdns stray\"", ttl: 300, comment: "ezdns-e2e"}')" | jq -r .result.id)
if [ -z "$stray_id" ] || [ "$stray_id" = null ]; then fail "could not create the stray record"; fi
tf v5 plan -no-color -out=tfplan -var a_value=192.0.2.20 -var txt_value=rotation=2 -var report_unmanaged=true >"${E2E_DIR}/plan.log" 2>&1 ||
    fail "plan with report_unmanaged: $(grep -E 'Error' "${E2E_DIR}/plan.log" | head -20)"
reported=$(tf v5 show -json tfplan | jq -r --arg label "$LABEL" '[.planned_values.outputs.unmanaged_records.value[] | select(.name | contains($label)) | .id] | sort | join(" ")')
[ "$reported" = "$stray_id" ] || fail "report_unmanaged: expected only ${stray_id} of this run, got '${reported}'"
grep -q "records that the configuration does not describe" "${E2E_DIR}/plan.log" || fail "report_unmanaged: no plan warning"
pass "report_unmanaged lists the stray record and none of the module"
# The whole zone is reported here (records of other runs and tools too): the stray
# record must be listed, the records of the module not
guard_unmanaged v5
listed=" ${listed} "
if [ "$guard_rc" != 1 ] || [[ "$listed" != *" ${stray_id} "* ]]; then
    fail "plan-guard --unmanaged: ${stray_id} not listed (exit ${guard_rc})"
fi
# The record keys have spaces: the ID is the last field
while read -r id; do
    [[ "$listed" != *" ${id} "* ]] || fail "plan-guard --unmanaged lists ${id}, a record of the module"
done < <(awk '{print $NF}' "${E2E_DIR}/ids-v5.txt")
pass "plan-guard --unmanaged lists the stray record and none of the module"
rc=0
tf v5 plan -no-color -var a_value=192.0.2.20 -var txt_value=rotation=2 -var report_unmanaged=true -var unmanaged_policy=error >"${E2E_DIR}/plan.log" 2>&1 || rc=$?
[ "$rc" != 0 ] || fail "unmanaged_policy = error: the plan passes with a stray record under the label"
grep -q 'unmanaged_policy is "error"' "${E2E_DIR}/plan.log" || fail "unmanaged_policy = error: the plan fails for another reason: $(grep -E 'Error' "${E2E_DIR}/plan.log" | head -5)"
pass "unmanaged_policy = error stops the plan for the stray record"

# Copies of configured records in another form of the value (a TXT in quotes, an MX
# target in upper case): the module matches them to the configured records, so they are
# in matched_records and not in unmanaged_records, and plan-guard --unmanaged lists them,
# as the state does not hold them. Cloudflare may refuse a copy as an identical record
# (code 81058, then no such copy can be in the zone); any other error fails. Only the
# error codes are printed, as the messages can hold the names
copy_ids=()
create_copy() {
    local out
    out=$(curl -sS -X POST -H "Authorization: Bearer ${CLOUDFLARE_API_TOKEN}" -H "Content-Type: application/json" "$api" -d "$2") ||
        fail "could not create the copy of $1"
    if [ "$(jq -r .success <<<"$out")" = true ]; then
        copy_ids+=("$(jq -r .result.id <<<"$out")")
    elif jq -e '[.errors[]?.code] | index(81058)' <<<"$out" >/dev/null; then
        echo "note: Cloudflare refuses the copy of $1 as an identical record"
    else
        fail "could not create the copy of $1: error codes $(jq -c '[.errors[]?.code]' <<<"$out")"
    fi
}
create_copy "a TXT record with quotes" "$(jq -n --arg name "${LABEL}.${E2E_ZONE_NAME}" \
    '{type: "TXT", name: $name, content: "\"v=spf1 -all\"", ttl: 300, comment: "ezdns-e2e"}')"
create_copy "an MX record with the target in upper case" "$(jq -n --arg name "${LABEL}.${E2E_ZONE_NAME}" \
    --arg target "MX.$(tr '[:lower:]' '[:upper:]' <<<"${E2E_ZONE_NAME%.}")" \
    '{type: "MX", name: $name, content: $target, priority: 10, ttl: 300, comment: "ezdns-e2e"}')"
if [ "${#copy_ids[@]}" -gt 0 ]; then
    tf v5 plan -no-color -out=tfplan -var a_value=192.0.2.20 -var txt_value=rotation=2 -var report_unmanaged=true >"${E2E_DIR}/plan.log" 2>&1 ||
        fail "plan with copies of configured records: $(grep -E 'Error' "${E2E_DIR}/plan.log" | head -20)"
    outputs=$(tf v5 show -json tfplan | jq -c '.planned_values.outputs | {matched: [.matched_records.value[].id], unmanaged: [.unmanaged_records.value[].id]}')
    guard_unmanaged v5
    listed=" ${listed} "
    for id in "${copy_ids[@]}"; do
        jq -e --arg id "$id" '.matched | index($id)' <<<"$outputs" >/dev/null || fail "matched_records: the copy ${id} is not matched to a configured record"
        jq -e --arg id "$id" '.unmanaged | index($id) | not' <<<"$outputs" >/dev/null || fail "unmanaged_records lists the copy ${id}"
        [[ "$listed" == *" ${id} "* ]] || fail "plan-guard --unmanaged: the copy ${id} is not listed (exit ${guard_rc})"
        curl -fsS -X DELETE -H "Authorization: Bearer ${CLOUDFLARE_API_TOKEN}" "${api}/${id}" >/dev/null || fail "could not delete the copy ${id}"
    done
    [ "$guard_rc" = 1 ] || fail "plan-guard --unmanaged: expected exit 1 with copies of configured records, got ${guard_rc}"
    pass "${#copy_ids[@]} copies of configured records in another form are in matched_records, and plan-guard --unmanaged lists them"
else
    pass "Cloudflare refuses copies of configured records in another form, so matched_records cannot hold one"
fi

# A record with ignore_changes = ["content"] keeps a value changed outside Terraform
acme_id=$(record_ids v5 | grep ' TXT acme ' | awk '{print $NF}')
[ -n "$acme_id" ] || fail "ignore_changes: the record is not in the state"
curl -fsS -X PATCH -H "Authorization: Bearer ${CLOUDFLARE_API_TOKEN}" -H "Content-Type: application/json" "${api}/${acme_id}" \
    -d '{"content": "\"changed outside\""}' >/dev/null || fail "ignore_changes: could not change the record"
srv_id=$(record_ids v5 | grep ' SRV xmpp ' | awk '{print $NF}')
[ -n "$srv_id" ] || fail "ignore_changes: the SRV record is not in the state"
curl -fsS -X PATCH -H "Authorization: Bearer ${CLOUDFLARE_API_TOKEN}" -H "Content-Type: application/json" "${api}/${srv_id}" \
    -d "$(jq -n --arg target "xmpp2.${E2E_ZONE_NAME}" '{data: {priority: 20, weight: 5, port: 5270, target: $target}}')" >/dev/null ||
    fail "ignore_changes: could not change the SRV record"
assert_no_changes v5 -var a_value=192.0.2.20 -var txt_value=rotation=2
pass "ignore_changes: a TXT content and SRV data changed outside Terraform plan no change"

# Scenario 2: the same records are adopted into an empty state. Provider v5 plans a
# one-time update without visible changes for imported structured records (SRV, ...)
summary=$(plan_summary import -var a_value=192.0.2.20 -var txt_value=rotation=2)
case "$summary" in
    "create=0 delete=0 update="*" import=${count} move=0") ;;
    *) fail "import: ${summary}, expected import=${count} and nothing created or deleted" ;;
esac
tf import apply -auto-approve -no-color tfplan >/dev/null
assert_no_changes import -var a_value=192.0.2.20 -var txt_value=rotation=2
# Every record was adopted with the ID of the record created in scenario 1
record_ids import >"${E2E_DIR}/ids-import.txt"
assert_same_ids "import" "${E2E_DIR}/ids-v5.txt" "${E2E_DIR}/ids-import.txt"
# The records stay managed by the state of scenario 1, which deletes them
rm -f "${E2E_DIR}/import/terraform.tfstate"*
pass "all ${count} records imported, no drift afterwards (${summary})"

# Scenario 3: names, a prefix of a record type and a CNAME target in Unicode through
# the idna submodule, stored in Punycode without drift
tf idna apply -auto-approve -no-color >"${E2E_DIR}/apply.log" || fail "idna apply: $(tail -40 "${E2E_DIR}/apply.log")"
assert_no_changes idna
names=$(qualified_names idna)
[ "${names% of *}" = "${names#* of }" ] || fail "idna: record_names are not all fully qualified (${names})"
punycode=$(tf idna output -json record_names | jq '[.[] | select(startswith("xn--"))] | length')
[ "$punycode" = 2 ] || fail "idna: expected 2 names in Punycode, got ${punycode}"
pass "idna: records with names in Unicode created in Punycode without drift (${names})"

# Saves the addresses of the records in the state of a directory (JSON, sorted), both
# resource types: a wrapper of provider v4 has cloudflare_record
save_addresses() {
    tf "$1" show -json | jq '
        [.values | .. | objects |
            select(.mode? == "managed" and (.type? == "cloudflare_dns_record" or .type? == "cloudflare_record")) | .address] | sort
    ' >"$2"
}

# Applies the configuration of a directory with a release, saves its record IDs and
# addresses, then switches the directory to the current checkout. The override changes
# only the source (removing it restores ../../.. in main.tf) and, before 3.0, the
# attribute of the name of ALIASES records, also for a destroy in cleanup. The module
# of the release is the root module, or a submodule of it (the third argument, as
# modules/dns/v4 for provider v4)
apply_release() {
    local dir=$1 tag=$2 submodule=${3:-} alias_attribute=name
    case "$tag" in v[0-2].*) alias_attribute=content ;; esac
    rm -rf "${E2E_DIR}/.${dir}-from"
    mkdir -p "${E2E_DIR}/.${dir}-from"
    # Archive from the repository root, git archive otherwise uses the current subdirectory.
    git -C "$(git rev-parse --show-toplevel)" archive "refs/tags/${tag}" | tar -x -C "${E2E_DIR}/.${dir}-from"
    if [ -n "$submodule" ]; then
        [ -f "${E2E_DIR}/.${dir}-from/${submodule}/main.tf" ] || fail "${dir}: archive of ${tag} does not contain ${submodule}"
    elif ! grep -q '^module "v5" {' "${E2E_DIR}/.${dir}-from/main.tf" ||
        [ ! -f "${E2E_DIR}/.${dir}-from/modules/dns/v5/main.tf" ]; then
        fail "${dir}: archive of ${tag} does not contain the root module and v5 wrapper"
    fi
    cat >"${E2E_DIR}/${dir}/source_override.tf" <<EOF
module "dns" {
  source = "../.${dir}-from${submodule:+/}${submodule}"
}

variable "alias_attribute" {
  default = "${alias_attribute}"
}
EOF
    tf "$dir" init -no-color >"${E2E_DIR}/${dir}.log" 2>&1 || fail "${dir}: init of ${tag}: $(tail -40 "${E2E_DIR}/${dir}.log")"
    tf "$dir" apply -auto-approve -no-color >"${E2E_DIR}/${dir}.log" 2>&1 || fail "${dir}: apply of ${tag}: $(tail -40 "${E2E_DIR}/${dir}.log")"
    record_ids "$dir" >"${E2E_DIR}/ids-${dir}-before.txt"
    # Capture addresses before moved blocks in the new source can rewrite the prior state.
    save_addresses "$dir" "${E2E_DIR}/ids-${dir}-addresses.json"
    rm "${E2E_DIR}/${dir}/source_override.tf"
    tf "$dir" init -no-color >"${E2E_DIR}/${dir}.log" 2>&1 || fail "${dir}: init of current checkout: $(tail -40 "${E2E_DIR}/${dir}.log")"
}

# Fails unless the saved plan of a directory only keeps, updates in place or moves the
# records of apply_release, with the given number of moves (any number without one).
# The addresses before are those of apply_release, or of the file in the third argument
assert_kept_records() {
    tf "$1" show -json tfplan | jq -e --slurpfile before "${3:-${E2E_DIR}/ids-${1}-addresses.json}" --argjson moves "${2:-null}" '
        [.resource_changes[]? | select(.mode == "managed" and (.type == "cloudflare_dns_record" or .type == "cloudflare_record"))] as $rc |
        ($rc | length) > 0 and
        all($rc[]; .change.actions == ["no-op"] or .change.actions == ["update"]) and
        $before[0] == ([$rc[] | .previous_address // .address] | sort) and
        ($moves == null or ([$rc[] | select(.previous_address and .previous_address != .address)] | length) == $moves)
    ' >/dev/null
}

# Scenario 4: upgrade the previous release to this checkout without losing records.
apply_release upgrade "$upgrade_from"
summary=$(plan_summary upgrade) || fail "upgrade: plan failed"
# Check the saved plan's actions, including both orders of a replacement.
assert_kept_records upgrade || fail "upgrade: expected only no-op, in-place updates or explicit moves (${summary})"
tf upgrade apply -auto-approve -no-color tfplan >"${E2E_DIR}/upgrade.log" 2>&1 || fail "upgrade: apply of saved plan: $(tail -40 "${E2E_DIR}/upgrade.log")"
record_ids upgrade >"${E2E_DIR}/ids-upgrade-after.txt"
assert_same_ids "upgrade" "${E2E_DIR}/ids-upgrade-before.txt" "${E2E_DIR}/ids-upgrade-after.txt"
assert_no_changes upgrade
pass "upgrade from ${upgrade_from}: same record IDs, no drift (${summary})"

# Generates dns_migration.tf in a directory with the command of docs/upgrading.md
# (To 3.0, normalized record keys) for the records at the address in the second
# argument, and keeps the map in ids-migration.json (the old keys to the new ones)
write_moved_blocks() {
    local dir=$1 address=$2 module
    module=${address%.cloudflare_*record}
    module=${module%.module.v[45]}
    echo "jsonencode(nonsensitive(${module}.state_migration))" | tf "$dir" console | tail -n 1 | jq 'fromjson' >"${E2E_DIR}/ids-migration.json" ||
        fail "${dir}: state_migration could not be read"
    jq -r --arg addr "$address" '
        def key: tojson | gsub("\\$\\{"; "$${") | gsub("%\\{"; "%%{");
        to_entries[] |
        "moved {",
        "  from = \($addr)[\(.key | key)]",
        "  to   = \($addr)[\(.value | key)]",
        "}", ""' "${E2E_DIR}/ids-migration.json" >"${E2E_DIR}/${dir}/dns_migration.tf"
}

# Scenario 5: the migration of docs/upgrading.md from 2.x to 3.0. Records written in
# forms that have another key in 3.0 are moved by the blocks generated from
# state_migration, with the command of the docs; the IDs of the records stay
migration_moves=7
apply_release migrate "$migrate_from"
write_moved_blocks migrate module.dns.module.v5.cloudflare_dns_record.record
entries=$(jq length "${E2E_DIR}/ids-migration.json")
[ "$entries" = "$migration_moves" ] || fail "migrate: expected ${migration_moves} keys in state_migration, got ${entries}"
summary=$(plan_summary migrate) || fail "migrate: plan failed"
assert_kept_records migrate "$migration_moves" || fail "migrate: expected ${migration_moves} moves and only no-op or in-place updates (${summary})"
tf migrate apply -auto-approve -no-color tfplan >"${E2E_DIR}/migrate.log" 2>&1 || fail "migrate: apply of saved plan: $(tail -40 "${E2E_DIR}/migrate.log")"
rm "${E2E_DIR}/migrate/dns_migration.tf"
record_ids migrate >"${E2E_DIR}/ids-migrate-after.txt"
assert_same_ids "migrate" "${E2E_DIR}/ids-migrate-before.txt" "${E2E_DIR}/ids-migrate-after.txt" "${E2E_DIR}/ids-migration.json"
assert_no_changes migrate
pass "migrate from ${migrate_from}: ${migration_moves} records moved to their new keys, same record IDs, no drift (${summary})"

# Scenario 6: the path of a configuration on provider v4, all on Terraform 1.9.0 and
# with the same record IDs at every step: v2.22.0 on the v4 wrapper, this checkout on
# the v4 wrapper (moved blocks from state_migration, the command of docs/upgrading.md),
# this checkout on the v5 wrapper (migrate-from-v4.tf, the state moves to
# cloudflare_dns_record)
v4path_moves=8
apply_release v4path "$migrate_from" modules/dns/v4
v4_address=module.dns.cloudflare_record.record
write_moved_blocks v4path "$v4_address"
entries=$(jq length "${E2E_DIR}/ids-migration.json")
[ "$entries" = "$v4path_moves" ] || fail "v4 path: expected ${v4path_moves} keys in state_migration, got ${entries}"
summary=$(plan_summary v4path) || fail "v4 path: plan of the v4 wrapper of 3.0 failed"
assert_kept_records v4path "$v4path_moves" || fail "v4 path: expected ${v4path_moves} moves and only no-op or in-place updates (${summary})"
tf v4path apply -auto-approve -no-color tfplan >"${E2E_DIR}/v4path.log" 2>&1 || fail "v4 path: apply of the v4 wrapper of 3.0: $(tail -40 "${E2E_DIR}/v4path.log")"
rm "${E2E_DIR}/v4path/dns_migration.tf"
record_ids v4path >"${E2E_DIR}/ids-v4path-v4.txt"
assert_same_ids "v4 path, v4 wrapper of 3.0" "${E2E_DIR}/ids-v4path-before.txt" "${E2E_DIR}/ids-v4path-v4.txt" "${E2E_DIR}/ids-migration.json"
assert_no_changes v4path
save_addresses v4path "${E2E_DIR}/ids-v4path-v4-addresses.json"
pass "v4 path: ${v4path_moves} records moved to their keys of 3.0 on the v4 wrapper, same record IDs, no drift (${summary})"

# Provider v5 on the v5 wrapper: the module of the same call, and the version of the
# provider (init -upgrade, the lock file holds 4.x)
cat >"${E2E_DIR}/v4path/source_override.tf" <<EOF
module "dns" {
  source = "../../../modules/dns/v5"
}
EOF
cat >"${E2E_DIR}/v4path/versions_override.tf" <<EOF
terraform {
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.26"
    }
  }
}
EOF
tf v4path init -upgrade -no-color >"${E2E_DIR}/v4path.log" 2>&1 || fail "v4 path: init of the v5 wrapper: $(tail -40 "${E2E_DIR}/v4path.log")"
v4path_count=$(($(wc -l <"${E2E_DIR}/ids-v4path-v4.txt")))
summary=$(plan_summary v4path) || fail "v4 path: plan of the v5 wrapper failed"
case "$summary" in
    "create=0 delete=0 "*) ;;
    *) fail "v4 path: switch to the v5 wrapper: ${summary}" ;;
esac
assert_kept_records v4path "$v4path_count" "${E2E_DIR}/ids-v4path-v4-addresses.json" || fail "v4 path: expected ${v4path_count} moves to cloudflare_dns_record and only in-place updates (${summary})"
# Provider v5 may report an inconsistent modified_on (different precision than in the
# migrated state) for some records on this first apply; the records are updated and
# the next plan is empty, so only this error is tolerated until
# https://github.com/cloudflare/terraform-provider-cloudflare/issues/7387 is fixed
only_modified_on_inconsistency() {
    local attributes
    grep -q "Provider produced inconsistent result after apply" "$1" || return 1
    attributes=$(grep -oE "unexpected new value: \.[a-z_]+" "$1" | sed 's/.*\.//' | sort -u)
    [ "$attributes" = "modified_on" ]
}
if ! tf v4path apply -auto-approve -no-color tfplan >"${E2E_DIR}/v4path.log" 2>&1; then
    only_modified_on_inconsistency "${E2E_DIR}/v4path.log" || fail "v4 path: apply of the v5 wrapper: $(tail -40 "${E2E_DIR}/v4path.log")"
    echo "note: provider reported the known modified_on inconsistency after the switch to v5"
fi
assert_no_changes v4path
record_ids v4path >"${E2E_DIR}/ids-v4path-v5.txt"
assert_same_ids "v4 path, v5 wrapper" "${E2E_DIR}/ids-v4path-v4.txt" "${E2E_DIR}/ids-v4path-v5.txt"
pass "v4 path: ${v4path_count} records moved to provider v5, same record IDs, no drift (${summary})"

echo "All end-to-end checks passed"
