---
name: absorption-cop
description: Thermodynamic analysis of an absorption refrigeration cycle (COP, heat duties, circulation ratio) — when the user asks to calculate or compare cycle performance.
---
# Absorption cycle performance (single-effect, steady state)

Compute, don't estimate: run it through analyze() and show every input. Do NOT search the
literature for property values or equilibrium data — CoolProp in the sandbox has them. At most one
research() call, only for a published COP range to sanity-check against; pure calculation requests
need none.

1. **Define the cycle.** Working pair (LiBr–H2O or NH3–H2O, or the user's), temperatures of
   evaporator, absorber, condenser and generator, cooling capacity, solution heat exchanger
   effectiveness. If the user gave none, use a stated textbook base case and label it as such.
2. **State points.** Number them (weak/strong solution, refrigerant states). For each: T, P,
   mass fraction, enthalpy, with the property source.
   - Water/ammonia/refrigerant properties: CoolProp PropsSI.
   - Aqueous LiBr: CoolProp's "INCOMP::LiBr[x]" (x = LiBr mass fraction) gives enthalpy,
     density and heat capacity, and the solution's equilibrium vapour pressure via
     PropsSI('P','T',T,'Q',0,'INCOMP::LiBr[x]') — e.g. about 3.0 kPa at 330 K, x = 0.55.
     Stay inside its documented T/x range (check CoolProp's incompressibles table), cite it as
     the property source, and cross-check one state point against a published table.
     Never invent a property; if a point is outside the range, say so.
3. **Balances.** Mass balance (total and absorbent) on the absorber and generator → circulation
   ratio f = m_strong/m_refrigerant. Energy balance on every component → Q_gen, Q_abs, Q_cond,
   Q_evap, pump work.
4. **Results.** COP = Q_evap / (Q_gen + W_pump). Check the energy balance closes
   (Q_gen + Q_evap + W_pump ≈ Q_abs + Q_cond, report the residual). Sanity-check against the
   typical single-effect range in the sources; if it falls outside, look for the error before
   reporting.
5. **Figures.** If useful, a COP-vs-generator-temperature sweep, saved as PNG.
6. Report inputs, assumptions, results with units, and the balance residual. Save the base case
   with remember() so later comparisons reuse it.
