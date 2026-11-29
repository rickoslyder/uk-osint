import OsintProofs.GeneratedTables

set_option maxRecDepth 4096

namespace OsintProofs

def allDistinct [DecidableEq α] : List α → Bool
  | [] => true
  | x :: xs => !(xs.contains x) && allDistinct xs

def dispatchKey (r : DispatchRow) :
    QueryRequirement × AuthRequirement × QueryKind × Bool × CircuitState :=
  (r.queryReq, r.authReq, r.queryKind, r.hasApiKey, r.circuitState)

def allQueryReqs : List QueryRequirement :=
  [.any, .postcodeOnly, .vehicleRegOnly, .companyNumberOnly]

def allAuthReqs : List AuthRequirement :=
  [.none, .optional, .required]

def allQueryKinds : List QueryKind :=
  [.postcode, .vehicleReg, .companyNumber, .general]

def allCircuitStates : List CircuitState :=
  [.closed, .circuitOpen, .halfOpen]

def allDispatchKeys :
    List (QueryRequirement × AuthRequirement × QueryKind × Bool × CircuitState) :=
  allQueryReqs.flatMap fun qr =>
    allAuthReqs.flatMap fun ar =>
      allQueryKinds.flatMap fun qk =>
        [false, true].flatMap fun hk =>
          allCircuitStates.map fun cs =>
            (qr, ar, qk, hk, cs)

def queryCompatible (req : QueryRequirement) (kind : QueryKind) : Bool :=
  match req with
  | .any => true
  | .postcodeOnly => kind == .postcode
  | .vehicleRegOnly => kind == .vehicleReg
  | .companyNumberOnly => kind == .companyNumber

/-! ## 1. Canonical 17-Source Registry Invariants -/

theorem registry_has_17_sources :
    sourceRegistry.length = 17 := by decide

theorem registry_source_ids_distinct :
    allDistinct (sourceRegistry.map (·.sourceId)) = true := by decide

theorem registry_query_params_distinct :
    allDistinct (sourceRegistry.map (·.queryParam)) = true := by decide

theorem registry_all_have_ui_tab_and_result_fields :
    sourceRegistry.all (fun s => !s.uiTab.isEmpty && s.resultFieldCount > 0) = true := by decide

/-! ## 2. Source Dispatch Eligibility Table Exhaustiveness, Disjointness & Safety -/

theorem dispatch_table_exhaustive_288 :
    dispatchTable.length = 288 := by decide

/-- Proves exact bijection (both 100% exhaustiveness and pairwise uniqueness/disjointness)
    between the exported Python dispatchTable keys and the full 4x3x4x2x3 Cartesian product. -/
theorem dispatch_table_bijective_with_cartesian_product :
    dispatchTable.map dispatchKey = allDispatchKeys := by decide

theorem dispatch_never_runs_when_circuit_open :
    dispatchTable.all (fun r =>
      !(r.circuitState == .circuitOpen) || r.decision != .run) = true := by decide

theorem dispatch_never_runs_when_required_auth_missing :
    dispatchTable.all (fun r =>
      !(r.authReq == .required && !r.hasApiKey) || r.decision != .run) = true := by decide

theorem dispatch_postcode_only_skips_non_postcode :
    dispatchTable.all (fun r =>
      !(r.queryReq == .postcodeOnly && r.queryKind != .postcode) ||
      r.decision == .skipQueryMismatch) = true := by decide

theorem dispatch_vehicle_only_skips_non_vehicle :
    dispatchTable.all (fun r =>
      !(r.queryReq == .vehicleRegOnly && r.queryKind != .vehicleReg) ||
      r.decision == .skipQueryMismatch) = true := by decide

theorem dispatch_company_num_only_skips_non_company_num :
    dispatchTable.all (fun r =>
      !(r.queryReq == .companyNumberOnly && r.queryKind != .companyNumber) ||
      r.decision == .skipQueryMismatch) = true := by decide

theorem dispatch_runs_iff_eligible_auth_ok_and_not_open :
    dispatchTable.all (fun r =>
      (r.decision == .run) ==
      (queryCompatible r.queryReq r.queryKind &&
       (r.authReq != .required || r.hasApiKey) &&
       r.circuitState != .circuitOpen)) = true := by decide

/-! ## 3. Multi-Source Search Verdict Table Totality & Disjointness -/

theorem verdict_table_exhaustive_8 :
    verdictTable.length = 8 := by decide

theorem verdict_inputs_unique :
    allDistinct (verdictTable.map (fun r => (r.hasSucceeded, r.hasFailed, r.hasResults))) = true := by
  decide

theorem verdict_partial_iff_mixed_outcomes :
    verdictTable.all (fun r =>
      (r.status == .partialResults) == (r.hasSucceeded && r.hasFailed)) = true := by decide

theorem verdict_failed_iff_failures_without_success :
    verdictTable.all (fun r =>
      (r.status == .failed) == (!r.hasSucceeded && r.hasFailed)) = true := by decide

theorem verdict_complete_iff_no_failures_and_results :
    verdictTable.all (fun r =>
      (r.status == .complete) == (!r.hasFailed && r.hasResults)) = true := by decide

theorem verdict_empty_iff_no_failures_and_no_results :
    verdictTable.all (fun r =>
      (r.status == .empty) == (!r.hasFailed && !r.hasResults)) = true := by decide

/-! ## 4. HTTP Error Classification, Retry & Circuit-Breaker Policy Soundness -/

theorem error_policy_exhaustive_10 :
    errorPolicyTable.length = 10 := by decide

theorem error_non_transient_never_retries_or_trips :
    errorPolicyTable.all (fun r =>
      let isNonTransient :=
        r.errorCode == .notFound || r.errorCode == .authError ||
        r.errorCode == .clientError || r.errorCode == .parseError ||
        r.errorCode == .circuitOpen || r.errorCode == .unknown
      !isNonTransient || (!r.retryable && !r.tripsCircuit)) = true := by decide

theorem error_transient_always_retries_and_trips :
    errorPolicyTable.all (fun r =>
      let isTransient :=
        r.errorCode == .rateLimited || r.errorCode == .serverError ||
        r.errorCode == .timeout || r.errorCode == .networkError
      !isTransient || (r.retryable && r.tripsCircuit)) = true := by decide

end OsintProofs
