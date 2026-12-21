type Weight = { grams: number; qty: number };

// Each line already includes the quantity. Only use quantities to divide
// the unallocated weight among lines that have no weight yet.
export function fitWeights(items: Weight[], gross: number): number[] | undefined {
  if (!items.length || !Number.isSafeInteger(gross) || gross < items.length) return;
  const weights = items.map(row => row.grams);
  const missing = weights.includes(0);
  let remaining = gross;
  const shares: { index: number; basis: number; remainder: number }[] = [];
  items.forEach(({ grams, qty }, index) => {
    if (missing && grams) remaining -= grams;
    else shares.push({ index, basis: missing ? qty : grams, remainder: 0 });
  });
  if (remaining < shares.length) return;

  // Give sub-gram lines the minimum first, then use largest remainders.
  // All products below are exact integers for the API's seven-digit inputs.
  let basis = shares.reduce((sum, row) => sum + row.basis, 0);
  shares.sort((a, b) => a.basis - b.basis);
  while (shares.length && shares[0].basis * remaining < basis) {
    const row = shares.shift()!;
    weights[row.index] = 1;
    remaining--;
    basis -= row.basis;
  }
  let extra = remaining;
  for (const row of shares) {
    const scaled = row.basis * remaining;
    weights[row.index] = Math.floor(scaled / basis);
    row.remainder = scaled % basis;
    extra -= weights[row.index];
  }
  shares.sort((a, b) => b.remainder - a.remainder || a.index - b.index);
  for (let i = 0; i < extra; i++) weights[shares[i].index]++;
  return weights;
}
