import 'dart:async';
import 'package:flutter/material.dart';
import '../../core/native_device.dart';
import '../../ui/design.dart';
import 'rest_clock.dart';

class RestTimer extends StatefulWidget {
  final RestClock clock;
  final NativeDevice device;
  const RestTimer({super.key, required this.clock, required this.device});
  @override
  State<RestTimer> createState() => _RestTimerState();
}

class _RestTimerState extends State<RestTimer> with WidgetsBindingObserver {
  Timer? ticker;
  String status = '后台提醒未启用；可在下方授权';
  int operation = 0;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    widget.clock.addListener(changed);
    ticker = Timer.periodic(const Duration(milliseconds: 250), (_) => tick());
  }

  void tick() {
    if (WidgetsBinding.instance.lifecycleState != AppLifecycleState.resumed) {
      return;
    }
    if (widget.clock.deadline != null && !widget.clock.running) {
      widget.clock.clear();
      message(context, '休息结束，可以开始下一组');
    }
    if (mounted) setState(() {});
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      tick();
      changed();
    }
  }

  void changed() {
    setState(() {});
    unawaited(runTask(context, synchronize));
  }

  Future<void> synchronize() async {
    final request = ++operation;
    final scheduled = await widget.device.restReminder(
      widget.clock.running
          ? widget.clock.deadline!.millisecondsSinceEpoch
          : null,
    );
    if (mounted && request == operation) {
      setState(() => status = scheduled ? '后台提醒已启用' : '仅应用内计时；后台提醒需要通知及闹钟权限');
    }
  }

  Future<void> authorize() async {
    await widget.device.requestRestNotifications();
    if (!mounted) return;
    final permissions = await widget.device.restPermissions();
    if (permissions['notifications'] == true &&
        permissions['exact_alarm'] != true) {
      await widget.device.openRestAlarmSettings();
    }
    if (mounted) await synchronize();
  }

  @override
  void dispose() {
    ticker?.cancel();
    widget.clock.removeListener(changed);
    WidgetsBinding.instance.removeObserver(this);
    // Leaving a training sheet ends its timer and scheduled notification.
    unawaited(widget.device.restReminder(null));
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text(
        widget.clock.active
            ? '组间休息 ${widget.clock.seconds}s${widget.clock.paused != null ? ' · 已暂停' : ''}'
            : '组间休息',
        style: const TextStyle(color: P.red, fontWeight: FontWeight.w700),
      ),
      Wrap(
        spacing: 4,
        children: [
          TextButton(
            onPressed: widget.clock.start,
            child: Text(widget.clock.active ? '重置 90s' : '开始 90s'),
          ),
          if (widget.clock.active) ...[
            TextButton(
              onPressed: widget.clock.extend,
              child: const Text('+15 秒'),
            ),
            TextButton(
              onPressed: widget.clock.paused != null
                  ? widget.clock.resume
                  : widget.clock.pause,
              child: Text(widget.clock.paused != null ? '继续' : '暂停'),
            ),
            TextButton(onPressed: widget.clock.clear, child: const Text('跳过')),
          ],
          TextButton(
            onPressed: () => runTask(context, authorize),
            child: const Text('启用后台提醒'),
          ),
        ],
      ),
      note(status),
    ],
  );
}
