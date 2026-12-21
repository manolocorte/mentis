---
name: absorption-cop
description: Thermodynamic analysis of an absorption refrigeration cycle (COP, heat duties, circulation ratio) — when the user asks to calculate or compare cycle performance.
---
# Absorption cycle performance (single-effect LiBr–H2O, steady state)

Compute, don't estimate: run it through analyze() and show every input. Do NOT search the
literature for property values — at most one research() call, only for a published COP range.
Pass the Analyst THIS procedure, not just the temperatures.

1. **Pressures.** P_evap = P_sat,water(T_evap), P_cond = P_sat,water(T_cond) (CoolProp 'Water').
2. **Concentrations — computed, never assumed.** Weak solution x_w (leaving absorber): solve
   P_sol(T_abs, x_w) = P_evap. Strong solution x_s (leaving generator): solve
   P_sol(T_gen, x_s) = P_cond. P_sol from CoolProp: PropsSI('P','T',T,'Q',0,'INCOMP::LiBr[x]')
   (x = LiBr mass fraction; checked: 35 °C/7 °C gives x_w ≈ 0.54, 85 °C/35 °C gives x_s ≈ 0.62).
   If x_s ≤ x_w the cycle cannot run at these temperatures — say so.
3. **Mass balances.** Per kg refrigerant: f = m_w/m_r = x_s/(x_s − x_w); m_s = m_w − m_r.
   m_r = Q_evap / (h_vap,evap − h_liq,cond).
4. **Enthalpies — the trap.** CoolProp's INCOMP::LiBr enthalpy has a DIFFERENT reference from
   CoolProp water (at 35 °C, x → 0 it gives 62.7 kJ/kg vs 146.6 for water) and no heat of mixing,
   so it is INVALID in balances that mix solution and water/steam streams. Use a published h(T,x)
   correlation consistent with IAPWS water — Pátek & Klomfar (2006), Int. J. Refrig. 29:566–578 —
   or another cited, consistent source. If no consistent correlation is available in the sources
   or uploads, STOP and say exactly that; never fall back to INCOMP enthalpies or assumed values.
5. **Energy balances.**
   Q_gen  = m_r·h_vap,gen + m_s·h_s,gen − m_w·h_w,in   (h_vap,gen: superheated vapour at P_cond, T_gen)
   Q_abs  = m_r·h_vap,evap + m_s·h_s,in − m_w·h_w,abs
   Q_cond = m_r·(h_vap,gen − h_liq,cond);  Q_evap = m_r·(h_vap,evap − h_liq,cond)
   With a solution heat exchanger of effectiveness ε, compute the in/out solution states from it.
6. **Mandatory checks before reporting.** Closure: |Q_gen + Q_evap + W_pump − Q_abs − Q_cond| /
   Q_gen < 1 %; report the residual. If it doesn't close, the result is wrong — do not report a
   COP. A COP inside the "typical range" proves nothing if the balance doesn't close.
7. **Report** inputs (K and °C), each state point (T, P, x, h, source), m_r, f, all Q, COP =
   Q_evap/(Q_gen + W_pump), and the residual. Plain-text equations, no LaTeX.
