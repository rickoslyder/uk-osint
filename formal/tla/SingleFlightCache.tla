---- MODULE SingleFlightCache ----
\* Models: src/uk_osint_nexus/primitives/cache.py, src/uk_osint_nexus/api/uk_sanctions.py
\*
\* Formal specification of the SingleFlightCache TTL deduplication protocol used to prevent
\* cache stampedes (e.g., concurrent cold/expired loads of the multi-MB UK Sanctions XML),
\* serialize new loaders behind any cancelling loader's async unwind (peak_active <= 1),
\* and guarantee that failed/cancelled fetches never poison the in-flight or cancelling slot.

EXTENDS FiniteSets, Integers

CONSTANTS
    Callers,          \* Finite set of concurrent caller IDs
    MaxTime,          \* Bounded discrete monotonic clock ticks
    TTL,              \* Cache TTL in ticks
    SingleFlight,     \* TRUE in Fixed; FALSE reproduces check-then-fetch stampede
    ClearSlotOnError, \* TRUE in Fixed; FALSE reproduces poisoned in-flight slot deadlock on error
    WaitCancelUnwind, \* TRUE in Fixed; FALSE reproduces overlapping loaders during async cancel unwind
    StaleOnError      \* TRUE to serve stale cached value when refresh fails

VARIABLES
    clock,            \* Discrete monotonic clock (0..MaxTime)
    cacheState,       \* "empty" | "loaded"
    cacheExpires,     \* Expiration tick of current cached value
    slotOccupied,     \* Whether _in_flight[key] holds an entry
    cancellingSlot,   \* Whether _cancelling[key] holds an unwinding cancelled flight
    activeFetches,    \* Subset of Callers whose upstream loader() is currently executing (incl. unwind)
    unwindingFetches, \* Subset of activeFetches currently unwinding after last waiter cancelled
    callerState       \* [Callers -> caller lifecycle state]

vars == <<clock, cacheState, cacheExpires, slotOccupied, cancellingSlot,
          activeFetches, unwindingFetches, callerState>>

CallerStates == {
    "idle", "fetching", "waiting", "waiting_unwind", "retrying",
    "done_ok", "done_stale", "done_err", "cancelled"
}

ActiveCallerStates == {"fetching", "waiting", "waiting_unwind", "retrying"}
TerminalStates == {"done_ok", "done_stale", "done_err", "cancelled"}

TypeOK ==
    /\ clock \in 0..MaxTime
    /\ cacheState \in {"empty", "loaded"}
    /\ cacheExpires \in 0..(MaxTime + TTL)
    /\ slotOccupied \in BOOLEAN
    /\ cancellingSlot \in BOOLEAN
    /\ activeFetches \subseteq Callers
    /\ unwindingFetches \subseteq activeFetches
    /\ callerState \in [Callers -> CallerStates]

Init ==
    /\ clock = 0
    /\ cacheState = "empty"
    /\ cacheExpires = 0
    /\ slotOccupied = FALSE
    /\ cancellingSlot = FALSE
    /\ activeFetches = {}
    /\ unwindingFetches = {}
    /\ callerState = [c \in Callers |-> "idle"]

IsFresh == cacheState = "loaded" /\ clock < cacheExpires

LiveFetches == activeFetches \ unwindingFetches

\* Common body of get_or_load(key, loader) entry / post-unwind retry
DoLookup(c) ==
    IF IsFresh THEN
        /\ callerState' = [callerState EXCEPT ![c] = "done_ok"]
        /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied,
                       cancellingSlot, activeFetches, unwindingFetches>>
    ELSE IF SingleFlight THEN
        IF WaitCancelUnwind /\ cancellingSlot THEN
            \* Wait for unwinding cancelled loader to finish cleanup before starting another
            /\ callerState' = [callerState EXCEPT ![c] = "waiting_unwind"]
            /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied,
                           cancellingSlot, activeFetches, unwindingFetches>>
        ELSE IF ~slotOccupied THEN
            /\ slotOccupied' = TRUE
            /\ activeFetches' = activeFetches \cup {c}
            /\ callerState' = [callerState EXCEPT ![c] = "fetching"]
            /\ UNCHANGED <<clock, cacheState, cacheExpires, cancellingSlot, unwindingFetches>>
        ELSE
            /\ callerState' = [callerState EXCEPT ![c] = "waiting"]
            /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied,
                           cancellingSlot, activeFetches, unwindingFetches>>
    ELSE
        \* Buggy non-single-flight path: every caller starts an upstream fetch concurrently
        /\ activeFetches' = activeFetches \cup {c}
        /\ callerState' = [callerState EXCEPT ![c] = "fetching"]
        /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied,
                       cancellingSlot, unwindingFetches>>

\* A caller invokes get_or_load(key, loader)
StartLookup(c) ==
    /\ callerState[c] = "idle"
    /\ DoLookup(c)

\* A caller awakened from cancelling.done.wait() re-enters the while-True loop
RetryAfterUnwind(c) ==
    /\ callerState[c] = "retrying"
    /\ DoLookup(c)

\* Active upstream loader succeeds, caches value, clears slot, and wakes all waiters
FetchSucceed(f) ==
    /\ f \in LiveFetches
    /\ cacheState' = "loaded"
    /\ cacheExpires' = clock + TTL
    /\ activeFetches' = activeFetches \ {f}
    /\ slotOccupied' = IF SingleFlight THEN FALSE ELSE slotOccupied
    /\ callerState' = [x \in Callers |->
           IF x = f /\ callerState[x] = "fetching" THEN "done_ok"
           ELSE IF SingleFlight /\ callerState[x] \in {"fetching", "waiting"} THEN "done_ok"
           ELSE callerState[x]]
    /\ UNCHANGED <<clock, cancellingSlot, unwindingFetches>>

\* Active upstream loader fails: clears slot in Fixed (ClearSlotOnError = TRUE),
\* serves stale value if loaded & StaleOnError, otherwise returns error to callers.
FetchFail(f) ==
    /\ f \in LiveFetches
    /\ activeFetches' = activeFetches \ {f}
    /\ slotOccupied' = IF ClearSlotOnError /\ SingleFlight THEN FALSE ELSE slotOccupied
    /\ LET outcome == IF StaleOnError /\ cacheState = "loaded" THEN "done_stale" ELSE "done_err"
       IN callerState' = [x \in Callers |->
              IF x = f /\ callerState[x] = "fetching" THEN outcome
              ELSE IF SingleFlight /\ callerState[x] \in {"fetching", "waiting"} THEN outcome
              ELSE callerState[x]]
    /\ UNCHANGED <<clock, cacheState, cacheExpires, cancellingSlot, unwindingFetches>>

\* A caller waiting on an in-flight fetch cancels (decrementing flight.waiters in finally).
\* If other waiters remain, the shared fetch keeps running undisturbed.
\* If this was the last waiter, detach _in_flight, record _cancelling (when WaitCancelUnwind),
\* and begin async cancel unwind of the loader task (still in activeFetches until unwind finishes).
CancelInFlightCaller(c) ==
    /\ callerState[c] \in {"fetching", "waiting"}
    /\ IF SingleFlight THEN
           LET remaining == {x \in Callers \ {c} : callerState[x] \in {"fetching", "waiting"}}
           IN IF remaining # {} THEN
                  /\ callerState' = [callerState EXCEPT ![c] = "cancelled"]
                  /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied,
                                 cancellingSlot, activeFetches, unwindingFetches>>
              ELSE
                  /\ \E f \in LiveFetches :
                         /\ unwindingFetches' = unwindingFetches \cup {f}
                         /\ slotOccupied' = IF ClearSlotOnError THEN FALSE ELSE slotOccupied
                         /\ cancellingSlot' = IF ClearSlotOnError /\ WaitCancelUnwind
                                              THEN TRUE ELSE cancellingSlot
                         /\ callerState' = [callerState EXCEPT ![c] = "cancelled"]
                         /\ UNCHANGED <<clock, cacheState, cacheExpires, activeFetches>>
       ELSE
           /\ c \in LiveFetches
           /\ unwindingFetches' = unwindingFetches \cup {c}
           /\ callerState' = [callerState EXCEPT ![c] = "cancelled"]
           /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied,
                          cancellingSlot, activeFetches>>

\* A caller awaiting cancelling.done.wait() or retrying cancels cleanly
CancelUnwindWaiter(c) ==
    /\ callerState[c] \in {"waiting_unwind", "retrying"}
    /\ callerState' = [callerState EXCEPT ![c] = "cancelled"]
    /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied,
                   cancellingSlot, activeFetches, unwindingFetches>>

\* An unwinding cancelled loader finishes its async finally cleanup, clears _cancelling,
\* and wakes any callers waiting on cancelling.done.wait() to retry the lookup loop.
FinishCancelUnwind(f) ==
    /\ f \in unwindingFetches
    /\ activeFetches' = activeFetches \ {f}
    /\ unwindingFetches' = unwindingFetches \ {f}
    /\ cancellingSlot' = IF unwindingFetches' = {} THEN FALSE ELSE cancellingSlot
    /\ callerState' = [x \in Callers |->
           IF callerState[x] = "waiting_unwind" /\ unwindingFetches' = {} THEN "retrying"
           ELSE callerState[x]]
    /\ UNCHANGED <<clock, cacheState, cacheExpires, slotOccupied>>

\* Discrete monotonic clock advances (allowing cached values to expire)
Tick ==
    /\ clock < MaxTime
    /\ clock' = clock + 1
    /\ UNCHANGED <<cacheState, cacheExpires, slotOccupied, cancellingSlot,
                   activeFetches, unwindingFetches, callerState>>

Next ==
    \/ \E c \in Callers :
           StartLookup(c) \/ RetryAfterUnwind(c)
           \/ CancelInFlightCaller(c) \/ CancelUnwindWaiter(c)
    \/ \E f \in activeFetches :
           FetchSucceed(f) \/ FetchFail(f) \/ FinishCancelUnwind(f)
    \/ Tick

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

\* ---- Safety Invariants ----

\* Anti-stampede & cancel-unwind serialization: at most one upstream loader runs concurrently.
AtMostOneInFlightFetch == Cardinality(activeFetches) <= 1

\* Cleanup guarantee: an occupied _in_flight slot must correspond to a live (non-unwinding) fetch.
NoPoisonedInFlightSlot == slotOccupied => LiveFetches # {}

\* Cleanup guarantee: an occupied _cancelling slot must correspond to an unwinding fetch.
NoPoisonedCancellingSlot == cancellingSlot => unwindingFetches # {}

\* No caller can be stuck waiting unless a live upstream fetch is running.
WaiterHasActiveFetch ==
    (\E c \in Callers : callerState[c] = "waiting") => LiveFetches # {}

\* No caller can be stuck waiting on cancel unwind unless a loader is unwinding.
UnwindWaiterHasUnwindingFetch ==
    (\E c \in Callers : callerState[c] = "waiting_unwind") => unwindingFetches # {}

\* Stale fallback is only ever delivered if a value was previously cached.
StaleOnlyWhenLoaded ==
    \A c \in Callers : callerState[c] = "done_stale" => cacheState = "loaded"

\* ---- Liveness Property ----

\* Every caller that enters get_or_load eventually reaches a terminal state.
EveryActiveCallerTerminates ==
    \A c \in Callers :
        (callerState[c] \in ActiveCallerStates) ~> (callerState[c] \in TerminalStates)

====
