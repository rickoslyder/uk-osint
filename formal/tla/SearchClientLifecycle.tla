---- MODULE SearchClientLifecycle ----
\* Models: src/uk_osint_nexus/web/static/js/state.js, src/uk_osint_nexus/web/static/js/app.js
\*
\* Formal specification of the frontend search state machine with monotonic request generation IDs,
\* AbortController cancellation, out-of-order HTTP responses, search_status === "failed" payloads,
\* current-request AbortError handling, partial failures, and explicit error recovery.

EXTENDS FiniteSets, Integers

CONSTANTS
    MaxGen,             \* Maximum number of search generations to explore
    GuardStale,         \* TRUE in Fixed (generation + AbortController); FALSE reproduces stale race
    ShowErrorState,     \* TRUE in Fixed (explicit error banner); FALSE reproduces blank-screen bug
    HandleCurrentAbort  \* TRUE in Fixed; FALSE reproduces current-request AbortError stranded spinner

VARIABLES
    gen,            \* Monotonic latest issued requestId (0..MaxGen)
    phase,          \* "idle" | "loading" | "success" | "partial" | "error" | "blank"
    displayedGen,   \* Generation ID of last successful results rendered (0 = none)
    maxDelivered,   \* Highest generation ever accepted into rendered results
    inFlight,       \* Set of requestIds currently in flight on the network
    aborted         \* Set of requestIds marked aborted by AbortController / SEARCH_CANCEL

vars == <<gen, phase, displayedGen, maxDelivered, inFlight, aborted>>

Phases == {"idle", "loading", "success", "partial", "error", "blank"}

TypeOK ==
    /\ gen \in 0..MaxGen
    /\ phase \in Phases
    /\ displayedGen \in 0..MaxGen
    /\ maxDelivered \in 0..MaxGen
    /\ inFlight \subseteq (1..MaxGen)
    /\ aborted \subseteq (1..MaxGen)

Init ==
    /\ gen = 0
    /\ phase = "idle"
    /\ displayedGen = 0
    /\ maxDelivered = 0
    /\ inFlight = {}
    /\ aborted = {}

\* User starts a new search (increments requestId; in Fixed aborts prior in-flight request)
StartSearch ==
    /\ gen < MaxGen
    /\ LET nextGen == gen + 1
       IN /\ gen' = nextGen
          /\ phase' = "loading"
          /\ inFlight' = inFlight \cup {nextGen}
          /\ aborted' = IF GuardStale THEN aborted \cup inFlight ELSE aborted
          /\ UNCHANGED <<displayedGen, maxDelivered>>

\* Network delivers HTTP 200 JSON for request r (possibly out-of-order!).
\* resultPhase \in {"success", "partial", "failed"} corresponds to classifyResponsePhase(data):
\* "failed" covers both search_status === "failed" (total_results === 0) and null/malformed payloads.
DeliverResponse(r, resultPhase) ==
    /\ r \in inFlight
    /\ resultPhase \in {"success", "partial", "failed"}
    /\ inFlight' = inFlight \ {r}
    /\ IF GuardStale /\ (r # gen \/ r \in aborted) THEN
           \* Fixed reducer drops stale / cancelled responses cleanly
           UNCHANGED <<gen, phase, displayedGen, maxDelivered, aborted>>
       ELSE IF resultPhase = "failed" THEN
           /\ phase' = IF ShowErrorState THEN "error" ELSE "blank"
           /\ UNCHANGED <<gen, displayedGen, maxDelivered, aborted>>
       ELSE
           /\ phase' = resultPhase
           /\ displayedGen' = r
           /\ maxDelivered' = IF r > maxDelivered THEN r ELSE maxDelivered
           /\ UNCHANGED <<gen, aborted>>

\* Network delivers a non-abort transport/HTTP error for request r
DeliverError(r) ==
    /\ r \in inFlight
    /\ inFlight' = inFlight \ {r}
    /\ IF GuardStale /\ (r # gen \/ r \in aborted) THEN
           UNCHANGED <<gen, phase, displayedGen, maxDelivered, aborted>>
       ELSE
           /\ phase' = IF ShowErrorState THEN "error" ELSE "blank"
           /\ UNCHANGED <<gen, displayedGen, maxDelivered, aborted>>

\* fetch() rejects with AbortError for request r (either superseded/cancelled OR an external
\* abort on the current active request).
DeliverAbort(r) ==
    /\ r \in inFlight
    /\ inFlight' = inFlight \ {r}
    /\ IF GuardStale /\ (r # gen \/ r \in aborted) THEN
           \* Stale or already-cancelled request abort -> ignored cleanly
           UNCHANGED <<gen, phase, displayedGen, maxDelivered, aborted>>
       ELSE IF HandleCurrentAbort THEN
           \* Current-request AbortError exits loading cleanly, restoring last successful results
           /\ phase' = IF displayedGen > 0 THEN "success" ELSE "idle"
           /\ UNCHANGED <<gen, displayedGen, maxDelivered, aborted>>
       ELSE
           \* Buggy reducer ignored isAbort unconditionally -> strands phase = "loading" forever!
           UNCHANGED <<gen, phase, displayedGen, maxDelivered, aborted>>

\* User clicks Cancel Search while loading (dispatches SEARCH_CANCEL)
CancelSearch ==
    /\ GuardStale
    /\ phase = "loading"
    /\ gen \in inFlight
    /\ aborted' = aborted \cup {gen}
    /\ phase' = IF displayedGen > 0 THEN "success" ELSE "idle"
    /\ UNCHANGED <<gen, displayedGen, maxDelivered, inFlight>>

Next ==
    \/ StartSearch
    \/ \E r \in inFlight :
           DeliverResponse(r, "success")
           \/ DeliverResponse(r, "partial")
           \/ DeliverResponse(r, "failed")
           \/ DeliverError(r)
           \/ DeliverAbort(r)
    \/ CancelSearch

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

\* ---- Safety Invariants ----

\* Never overwrite newer rendered results with an older stale response.
NoStaleOverwrite == displayedGen >= maxDelivered

\* Never prematurely hide the loading spinner while the active latest request is still in flight.
NoPrematureSpinnerClear ==
    (gen > 0 /\ gen \in inFlight /\ gen \notin aborted) => (phase = "loading")

\* Never trap the user on a blank screen when an error or all-sources-failed response occurs.
NoBlankErrorScreen == phase # "blank"

\* Never stay stuck in loading after the latest request has settled (including current-request abort).
NoStuckSpinnerWhenSettled ==
    (gen > 0 /\ gen \notin inFlight) => (phase # "loading")

\* ---- Liveness Property ----

\* Whenever the UI enters loading, it eventually leaves loading (success, partial, error, or cancel).
LoadingEventuallySettles == (phase = "loading") ~> (phase # "loading")

====
