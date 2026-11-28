---- MODULE SingleFlightCache ----
\* Models: src/uk_osint_nexus/primitives/cache.py, src/uk_osint_nexus/api/uk_sanctions.py, src/uk_osint_nexus/primitives/resilience.py
\*
\* Formal specification of the SingleFlightCache TTL deduplication protocol used to prevent
\* cache stampedes (e.g., concurrent cold/expired loads of the multi-MB UK Sanctions XML)
\* and guarantee that failed/cancelled fetches never poison the in-flight slot.

EXTENDS FiniteSets, Integers

CONSTANTS
    Callers,          \* Finite set of concurrent caller IDs
    MaxTime,          \* Bounded discrete monotonic clock ticks
    TTL,              \* Cache TTL in ticks
    SingleFlight,     \* TRUE in Fixed; FALSE reproduces UKSanctionsClient check-then-fetch stampede
    ClearSlotOnError, \* TRUE in Fixed; FALSE reproduces poisoned in-flight slot deadlock on error
    StaleOnError      \* TRUE to serve stale cached value when refresh fails

VARIABLES
    clock,            \* Discrete monotonic clock (0..MaxTime)
    cacheState,       \* "empty" | "loaded"
    cacheExpires,     \* Expiration tick of current cached value
    slotOccupied,     \* Whether _in_flight[key] holds an entry
    activeFetches,    \* Subset of Callers currently running upstream loader()
    callerState       \* [Callers -> caller lifecycle state]

vars == <<clock, cacheState, cacheExpires, slotOccupied, activeFetches, callerState>>

CallerStates == {
    "idle", "fetching", "waiting",
    "done_ok", "done_stale", "done_err", "cancelled"
}

TerminalStates == {"done_ok", "done_stale", "done_err", "cancelled"}

TypeOK ==
    /\ clock \in 0..MaxTime
    /\ cacheState \in {"empty", "loaded"}
    /\ cacheExpires \in 0..(MaxTime + TTL)
    /\ slotOccupied \in BOOLEAN
    /\ activeFetches \subseteq Callers
    /\ callerState \in [Callers -> CallerStates]

Init ==
    /\ clock = 0
    /\ cacheState = "empty"
    /\ cacheExpires = 0
    /\ slotOccupied = FALSE
    /\ activeFetches = {}
    /\ callerState = [c \in Callers |-> "idle"]

IsFresh == cacheState = "loaded" /\ clock < cacheExpires

\* A caller invokes get_or_load(key, loader)
StartLookup(c) ==
    /\ callerState[c] = "idle"
    /\ IF IsFresh THEN
           /\ callerState' = [callerState EXCEPT ![c] = "done_ok"]
           /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied, activeFetches>>
       ELSE IF SingleFlight THEN
           IF ~slotOccupied THEN
               /\ slotOccupied' = TRUE
               /\ activeFetches' = activeFetches \cup {c}
               /\ callerState' = [callerState EXCEPT ![c] = "fetching"]
               /\ UNCHANGED <<clock, cacheState, cacheExpires>>
           ELSE
               /\ callerState' = [callerState EXCEPT ![c] = "waiting"]
               /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied, activeFetches>>
       ELSE
           \* Buggy non-single-flight path: every caller starts an upstream fetch concurrently
           /\ activeFetches' = activeFetches \cup {c}
           /\ callerState' = [callerState EXCEPT ![c] = "fetching"]
           /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied>>

\* Active upstream loader succeeds, caches value, clears slot, and wakes all waiters
FetchSucceed(c) ==
    /\ c \in activeFetches
    /\ callerState[c] = "fetching"
    /\ cacheState' = "loaded"
    /\ cacheExpires' = clock + TTL
    /\ activeFetches' = activeFetches \ {c}
    /\ slotOccupied' = FALSE
    /\ callerState' = [x \in Callers |->
           IF x = c \/ callerState[x] = "waiting" THEN "done_ok"
           ELSE callerState[x]]
    /\ UNCHANGED <<clock>>

\* Active upstream loader fails: clears slot in Fixed (ClearSlotOnError = TRUE),
\* serves stale value if loaded & StaleOnError, otherwise returns error to callers.
FetchFail(c) ==
    /\ c \in activeFetches
    /\ callerState[c] = "fetching"
    /\ activeFetches' = activeFetches \ {c}
    /\ slotOccupied' = IF ClearSlotOnError THEN FALSE ELSE slotOccupied
    /\ LET outcome == IF StaleOnError /\ cacheState = "loaded" THEN "done_stale" ELSE "done_err"
       IN callerState' = [x \in Callers |->
              IF x = c \/ callerState[x] = "waiting" THEN outcome
              ELSE callerState[x]]
    /\ UNCHANGED <<clock, cacheState, cacheExpires>>

\* A coalesced waiter cancels without disrupting the shared upstream fetch
CancelWaiter(c) ==
    /\ callerState[c] = "waiting"
    /\ callerState' = [callerState EXCEPT ![c] = "cancelled"]
    /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied, activeFetches>>

\* If the sole fetcher cancels and no other waiters remain, cancel task and detach slot
CancelSoloFetcher(c) ==
    /\ c \in activeFetches
    /\ callerState[c] = "fetching"
    /\ ~\E w \in Callers : callerState[w] = "waiting"
    /\ activeFetches' = activeFetches \ {c}
    /\ slotOccupied' = IF ClearSlotOnError THEN FALSE ELSE slotOccupied
    /\ callerState' = [callerState EXCEPT ![c] = "cancelled"]
    /\ UNCHANGED <<clock, cacheState, cacheExpires>>

\* Discrete monotonic clock advances (allowing cached values to expire)
Tick ==
    /\ clock < MaxTime
    /\ clock' = clock + 1
    /\ UNCHANGED <<cacheState, cacheExpires, slotOccupied, activeFetches, callerState>>

Next ==
    \/ \E c \in Callers :
           StartLookup(c) \/ FetchSucceed(c) \/ FetchFail(c)
           \/ CancelWaiter(c) \/ CancelSoloFetcher(c)
    \/ Tick

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

\* ---- Safety Invariants ----

\* Anti-stampede: at most one upstream fetch executes concurrently for a key.
AtMostOneInFlightFetch == Cardinality(activeFetches) <= 1

\* Cleanup guarantee: an occupied in-flight slot must always correspond to a live fetch.
NoPoisonedInFlightSlot == slotOccupied => activeFetches # {}

\* No caller can be stuck waiting unless a live upstream fetch is running.
WaiterHasActiveFetch ==
    (\E c \in Callers : callerState[c] = "waiting") => activeFetches # {}

\* Stale fallback is only ever delivered if a value was previously cached.
StaleOnlyWhenLoaded ==
    \A c \in Callers : callerState[c] = "done_stale" => cacheState = "loaded"

\* ---- Liveness Property ----

\* Every caller that begins fetching or waiting eventually reaches a terminal state.
EveryActiveCallerTerminates ==
    \A c \in Callers :
        (callerState[c] \in {"fetching", "waiting"}) ~> (callerState[c] \in TerminalStates)

====
