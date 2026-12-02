// Same formula as uplift/stats.py (sample_size_per_variant, days_needed).
// Pure TypeScript with erasable syntax only, so Deno (edge) and Node (parity test) both run it.

// Inverse standard normal CDF, Acklam's algorithm (relative error < 1.2e-9).
export function normInv(p: number): number {
  if (!(p > 0 && p < 1)) throw new Error("p must be in (0, 1)");
  const a = [-3.969683028665376e1, 2.209460984245205e2, -2.759285104469687e2,
    1.38357751867269e2, -3.066479806614716e1, 2.506628277459239];
  const b = [-5.447609879822406e1, 1.615858368580409e2, -1.556989798598866e2,
    6.680131188771972e1, -1.328068155288572e1];
  const c = [-7.784894002430293e-3, -3.223964580411365e-1, -2.400758277161838,
    -2.549732539343734, 4.374664141464968, 2.938163982698783];
  const d = [7.784695709041462e-3, 3.224671290700398e-1, 2.445134137142996,
    3.754408661907416];
  const pLow = 0.02425;
  if (p < pLow) {
    const q = Math.sqrt(-2 * Math.log(p));
    return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) /
      ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1);
  }
  if (p > 1 - pLow) {
    const q = Math.sqrt(-2 * Math.log(1 - p));
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) /
      ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1);
  }
  const q = p - 0.5;
  const r = q * q;
  return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q /
    (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1);
}

export const ALPHA = 0.02;
export const POWER = 0.8;

export function sampleSizePerVariant(baseline: number, minUplift: number,
  alpha: number = ALPHA, power: number = POWER): number {
  const p1 = baseline;
  const p2 = baseline * (1 + minUplift);
  if (!(p1 > 0 && p1 < 1 && p2 > 0 && p2 < 1) || p1 === p2) {
    throw new Error("baseline and uplift must give two distinct rates in (0, 1)");
  }
  const pbar = (p1 + p2) / 2;
  const za = normInv(1 - alpha / 2);
  const zb = normInv(power);
  const num = (za * Math.sqrt(2 * pbar * (1 - pbar)) +
    zb * Math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))) ** 2;
  return Math.ceil(num / (p2 - p1) ** 2);
}

export function daysNeeded(nPerVariant: number, dailyUsersPerVariant: number): number {
  if (!(dailyUsersPerVariant > 0)) throw new Error("dailyUsersPerVariant must be positive");
  return Math.ceil(nPerVariant / dailyUsersPerVariant);
}
