import 'package:flutter/material.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

/// 1 秒主观状态打卡 + 手机硬件计步同步条（Layer-1 瞬时上下文感知入口）。
class CheckinPanel extends StatefulWidget {
  final String date;
  const CheckinPanel({super.key, required this.date});

  @override
  State<CheckinPanel> createState() => _CheckinPanelState();
}

class _CheckinPanelState extends State<CheckinPanel> {
  static const _quickTags = ['熬夜', '加班', '膝盖不适', '肩颈酸痛', '下雨', '没空做饭'];

  int _seenRevision = -1;
  Json? _checkin;
  int _selectedEnergy = 2;
  final Set<String> _selectedTags = {};
  bool _saving = false;
  bool _syncingSteps = false;
  bool _loaded = false;

  Future<void> _load(AppController app) async {
    try {
      final data = await app.api.get('/checkins/today?date=${widget.date}');
      if (!mounted) return;
      if (!data.containsKey('allowed_tags')) {
        setState(() => _loaded = false);
        return;
      }
      final item = data['checkin'];
      setState(() {
        _loaded = true;
        if (item is Map) {
          _checkin = object(item);
          _selectedEnergy = _checkin!.i('energy_level', 2);
          _selectedTags
            ..clear()
            ..addAll((_checkin!['tags'] as List? ?? []).map((e) => '$e'));
        } else {
          _checkin = null;
        }
      });
    } catch (_) {
      // Non-blocking enhancement: keep home ledger usable even if offline.
      if (mounted) setState(() => _loaded = false);
    }
  }

  Future<void> _submit(BuildContext context, AppController app, int energy) async {
    setState(() {
      _selectedEnergy = energy;
      _saving = true;
    });
    try {
      final res = await app.api.post('/checkins/today', {
        'energy_level': energy,
        'tags': _selectedTags.toList(),
        'fetch_weather': true,
      });
      if (!context.mounted) return;
      setState(() {
        _checkin = res.obj('checkin');
      });
      final hasCard = res['card'] is Map && object(res['card']).s('id').isNotEmpty;
      message(
        context,
        hasCard ? '状态已更新，弹性调度 Agent 已生成新建议' : '今日状态已记录，已同步至感知记忆层',
      );
      app.refresh();
    } on Exception catch (error) {
      if (context.mounted) message(context, error);
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _syncHardwareSteps(BuildContext context, AppController app) async {
    setState(() => _syncingSteps = true);
    try {
      final reading = await app.syncPhoneSteps();
      if (!context.mounted) return;
      message(context, '已同步手机计步：${reading.steps} 步（${reading.source}）');
    } on Exception catch (error) {
      if (context.mounted) message(context, error);
    } finally {
      if (mounted) setState(() => _syncingSteps = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (widget.date != today()) return const SizedBox.shrink();
    final app = AppScope.of(context);
    if (app.revision != _seenRevision) {
      _seenRevision = app.revision;
      _load(app);
    }
    if (!_loaded) return const SizedBox.shrink();

    final weather = _checkin?.obj('weather');
    final hasWeather = weather != null && weather.isNotEmpty;
    const levels = [
      (1, '😴 疲惫', P.red),
      (2, '🙂 一般', P.blue),
      (3, '⚡ 充沛', P.green),
    ];

    return Panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(Icons.bolt_rounded, size: 18, color: P.cyan),
              const SizedBox(width: 6),
              const Expanded(
                child: Text(
                  '1 秒状态感知',
                  style: TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
                ),
              ),
              if (hasWeather)
                pill(
                  '${weather.s('city')} ${weather.s('condition')} ${weather['temperature_c']}°C',
                ),
              const SizedBox(width: 6),
              InkWell(
                borderRadius: BorderRadius.circular(20),
                onTap: _syncingSteps ? null : () => _syncHardwareSteps(context, app),
                child: pill(_syncingSteps ? '同步中…' : '同步计步'),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Row(
            children: [
              for (final item in levels) ...[
                Expanded(
                  child: Padding(
                    padding: EdgeInsets.only(right: item.$1 < 3 ? 8 : 0),
                    child: ChoiceChip(
                      selected: _checkin != null && _selectedEnergy == item.$1,
                      label: Center(
                        child: Text(
                          item.$2,
                          style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600),
                        ),
                      ),
                      selectedColor: item.$3.withValues(alpha: 0.16),
                      onSelected: _saving
                          ? null
                          : (_) => _submit(context, app, item.$1),
                    ),
                  ),
                ),
              ],
            ],
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 6,
            runSpacing: 6,
            children: _quickTags.map((tag) {
              final active = _selectedTags.contains(tag);
              return FilterChip(
                label: Text(tag, style: const TextStyle(fontSize: 11)),
                selected: active,
                visualDensity: VisualDensity.compact,
                onSelected: _saving
                    ? null
                    : (selected) {
                        setState(() {
                          if (selected) {
                            _selectedTags.add(tag);
                          } else {
                            _selectedTags.remove(tag);
                          }
                        });
                        if (_checkin != null) {
                          _submit(context, app, _selectedEnergy);
                        }
                      },
              );
            }).toList(),
          ),
          if (_checkin != null)
            Padding(
              padding: const EdgeInsets.only(top: 6),
              child: note(
                '当前感知：${_checkin!.s('energy_label')}'
                '${_selectedTags.isEmpty ? '' : ' · ${_selectedTags.join('、')}'}'
                '（${app.device.hardwareSensor.platformLabel}）',
              ),
            ),
        ],
      ),
    );
  }
}
