import Lake
open Lake DSL

package «osint-proofs» where
  -- Pure Lean 4 proofs using kernel `decide` (no Mathlib).

@[default_target]
lean_lib «OsintProofs» where
  srcDir := "."
