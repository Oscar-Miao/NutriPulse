/// Largest-remainder rounding keeps displayed energy percentages at 100%.
List<int>? macroPercentages(List<double> grams) {
  final energy = [grams[0] * 4, grams[1] * 4, grams[2] * 9];
  final total = energy.reduce((a, b) => a + b);
  if (total == 0) return null;
  final raw = energy.map((value) => value * 100 / total).toList();
  final rounded = raw.map((value) => value.floor()).toList();
  final order = [0, 1, 2]
    ..sort((a, b) {
      final difference = (raw[b] - rounded[b]).compareTo(raw[a] - rounded[a]);
      return difference == 0 ? a.compareTo(b) : difference;
    });
  final missing = 100 - rounded.reduce((a, b) => a + b);
  for (var i = 0; i < missing; i++) {
    rounded[order[i]]++;
  }
  return rounded;
}
