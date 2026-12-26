import 'package:flutter/material.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

/// Clean Apple Health style 1-second subjective energy check-in & hardware pedometer sync.
class CheckinPanel extends StatefulWidget {
  final String date;
  const CheckinPanel({super.key, required this.date});

  @override
  State<CheckinPanel> createState() => _CheckinPanelState();
}

class _CheckinPanelState extends State<CheckinPanel> {
  static const _quickTags = ['熬夜', '加班', '膝盖不适', '肩颈酸痛', '下雨', '没空做饭'];
  static const _cities = <String, (double, double)>{
    '深圳': (22.54, 114.06),
    '北京': (39.90, 116.41),
    '上海': (31.23, 121.47),
    '广州': (23.13, 113.26),
    '杭州': (30.27, 120.15),
    '成都': (30.57, 104.07),
    '南京': (32.06, 118.80),
    '武汉': (30.59, 114.31),
    '西安': (34.34, 108.94),
  };

  int _seenRevision = -1;
  Json? _checkin;
  String? _selectedCity;
  int _selectedEnergy = 2;
  final Set<String> _selectedTags = {};
  bool _saving = false;
  bool _syncingSteps = false;
  bool _loaded = false;

  Future<void> _loadSavedCity(AppController app) async {
    try {
      final savedCity = await app.device.read('weather_city');
      if (mounted && savedCity != null && _cities.containsKey(savedCity)) {
        setState(() => _selectedCity = savedCity);
      }
    } catch (_) {}
  }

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
      _loadSavedCity(app);
    } catch (_) {
      if (mounted) setState(() => _loaded = false);
    }
  }

  Future<void> _pickCity(BuildContext context, AppController app) async {
    final picked = await showModalBottomSheet<String>(
      context: context,
      useSafeArea: true,
      backgroundColor: P.surface,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (c) => Padding(
        padding: const EdgeInsets.fromLTRB(16, 16, 16, 24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Padding(
              padding: EdgeInsets.symmetric(horizontal: 8, vertical: 6),
              child: Text(
                '选择天气定位城市',
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700),
              ),
            ),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                for (final city in _cities.keys)
                  ChoiceChip(
                    label: Text(city),
                    selected: (_selectedCity ?? _checkin?.obj('weather').s('city')) == city,
                    onSelected: (_) => Navigator.pop(c, city),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
    if (picked == null || !mounted || !context.mounted) return;
    await app.device.write('weather_city', picked);
    setState(() => _selectedCity = picked);
    if (!context.mounted) return;
    await _submit(context, app, _selectedEnergy);
  }

  Future<void> _submit(BuildContext context, AppController app, int energy) async {
    setState(() {
      _selectedEnergy = energy;
      _saving = true;
    });
    try {
      final city = _selectedCity;
      final coords = city != null ? _cities[city] : null;
      final res = await app.api.post('/checkins/today', {
        'energy_level': energy,
        'tags': _selectedTags.toList(),
        'fetch_weather': true,
        if (city != null && coords != null) ...{
          'city': city,
          'lat': coords.$1,
          'lon': coords.$2,
        },
      });
      if (!context.mounted) return;
      setState(() {
        _checkin = res.obj('checkin');
      });
      final hasCard = res['card'] is Map && object(res['card']).s('id').isNotEmpty;
      message(
        context,
        hasCard ? '状态已更新，智能调度已刷新今日建议' : '今日精力状态已记录',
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
      message(context, '已同步手机计步：${reading.steps} 步');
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
      (1, '偏低'),
      (2, '平稳'),
      (3, '充沛'),
    ];

    return Panel(
      padding: const EdgeInsets.all(14),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(Icons.bolt_rounded, size: 16, color: P.indigo),
              const SizedBox(width: 5),
              const Expanded(
                child: Text(
                  '1 秒状态感知',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontWeight: FontWeight.w600,
                    fontSize: 13.5,
                    color: P.indigo,
                  ),
                ),
              ),
              if (hasWeather) ...[
                Flexible(
                  child: InkWell(
                    borderRadius: BorderRadius.circular(8),
                    onTap: _saving ? null : () => _pickCity(context, app),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 4,
                        vertical: 2,
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          const Icon(
                            Icons.location_on_outlined,
                            size: 13,
                            color: P.secondary,
                          ),
                          const SizedBox(width: 2),
                          Flexible(
                            child: Text(
                              '${weather.s('city')} ${weather.s('condition')} ${weather['temperature_c']}°',
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: const TextStyle(
                                fontSize: 12,
                                color: P.secondary,
                              ),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
                const SizedBox(width: 6),
              ] else ...[
                InkWell(
                  borderRadius: BorderRadius.circular(8),
                  onTap: _saving ? null : () => _pickCity(context, app),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(
                      horizontal: 4,
                      vertical: 2,
                    ),
                    child: Text(
                      _selectedCity ?? '选城市',
                      style: const TextStyle(fontSize: 12, color: P.secondary),
                    ),
                  ),
                ),
                const SizedBox(width: 8),
              ],
              InkWell(
                borderRadius: BorderRadius.circular(8),
                onTap: _syncingSteps ? null : () => _syncHardwareSteps(context, app),
                child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
                  child: Text(
                    _syncingSteps ? '同步中…' : '同步计步',
                    style: const TextStyle(
                      fontSize: 12.5,
                      fontWeight: FontWeight.w600,
                      color: P.blue,
                    ),
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          // Authentic iOS Segmented Control for subjective energy level (zero emoji)
          Container(
            padding: const EdgeInsets.all(3),
            decoration: BoxDecoration(
              color: P.background,
              borderRadius: BorderRadius.circular(10),
            ),
            child: Row(
              children: [
                for (final item in levels)
                  Expanded(
                    child: GestureDetector(
                      onTap: _saving ? null : () => _submit(context, app, item.$1),
                      child: AnimatedContainer(
                        duration: const Duration(milliseconds: 160),
                        padding: const EdgeInsets.symmetric(vertical: 7),
                        decoration: BoxDecoration(
                          color: _checkin != null && _selectedEnergy == item.$1
                              ? P.surface
                              : Colors.transparent,
                          borderRadius: BorderRadius.circular(8),
                          boxShadow: _checkin != null && _selectedEnergy == item.$1
                              ? const [
                                  BoxShadow(
                                    color: Color(0x14000000),
                                    blurRadius: 4,
                                    offset: Offset(0, 1),
                                  ),
                                ]
                              : null,
                        ),
                        child: Center(
                          child: Text(
                            item.$2,
                            style: TextStyle(
                              fontSize: 13,
                              fontWeight: FontWeight.w600,
                              color: _checkin != null && _selectedEnergy == item.$1
                                  ? P.ink
                                  : P.secondary,
                            ),
                          ),
                        ),
                      ),
                    ),
                  ),
              ],
            ),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 6,
            runSpacing: 6,
            children: _quickTags.map((tag) {
              final active = _selectedTags.contains(tag);
              return FilterChip(
                label: Text(
                  tag,
                  style: TextStyle(
                    fontSize: 11.5,
                    fontWeight: active ? FontWeight.w600 : FontWeight.w500,
                    color: active ? P.indigo : P.secondary,
                  ),
                ),
                selected: active,
                showCheckmark: false,
                selectedColor: P.softIndigo,
                backgroundColor: P.background,
                visualDensity: VisualDensity.compact,
                materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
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
        ],
      ),
    );
  }
}
