import 'package:flutter/foundation.dart';

/// The deadline, rather than periodic tick count, determines remaining time.
class RestClock extends ChangeNotifier {
  final DateTime Function() now;
  DateTime? deadline;
  Duration? paused;
  RestClock({DateTime Function()? now}) : now = now ?? DateTime.now;

  Duration get remaining {
    final value = paused ?? deadline?.difference(now()) ?? Duration.zero;
    return value.isNegative ? Duration.zero : value;
  }

  int get seconds => (remaining.inMilliseconds / 1000).ceil();
  bool get running => deadline != null && remaining > Duration.zero;
  bool get active => deadline != null || paused != null;

  void start() {
    paused = null;
    deadline = now().add(const Duration(seconds: 90));
    notifyListeners();
  }

  void extend() {
    if (paused != null) {
      paused = paused! + const Duration(seconds: 15);
    } else if (running) {
      deadline = deadline!.add(const Duration(seconds: 15));
    }
    notifyListeners();
  }

  void pause() {
    paused = remaining;
    deadline = null;
    notifyListeners();
  }

  void resume() {
    deadline = now().add(paused!);
    paused = null;
    notifyListeners();
  }

  void clear() {
    deadline = null;
    paused = null;
    notifyListeners();
  }
}
