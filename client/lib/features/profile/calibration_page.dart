import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

class CalibrationPage extends StatefulWidget {
  const CalibrationPage({super.key});
  @override
  State<CalibrationPage> createState() => _CalibrationPageState();
}

class _CalibrationPageState extends State<CalibrationPage> {
  Json? state, proposal;
  int days = 28;
  bool intakeComplete = false,
      reviewed = false,
      started = false,
      busy = false,
      confirming = false,
      submitting = false;
  String? error;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!started) {
      started = true;
      load();
    }
  }

  Future<void> load() async {
    final api = AppScope.of(context).api;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result = await api.get('/metabolism/calibrations');
      if (!mounted) return;
      if (result['metabolism'] is! Map ||
          result['items'] is! List ||
          !(result['items'] as List).every((row) => row is Map) ||
          result['calibration'] != null && result['calibration'] is! Map ||
          result.obj('metabolism')['version'] is! String ||
          ![
            'activity',
            'trend',
          ].contains(result.obj('metabolism')['tdee_method']) ||
          result
              .rows('items')
              .any(
                (row) =>
                    row['id'] is! String ||
                    row['tdee_kcal'] is! num ||
                    row['period_start'] is! String ||
                    row['period_end'] is! String,
              )) {
        throw ApiException('校准状态响应无效', code: 'INVALID_RESPONSE');
      }
      setState(() {
        state = result;
        proposal = null;
      });
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  void validateSnapshot(Json snapshot) {
    if (['daily_intake', 'used_measurements', 'unused_measurements'].any(
      (key) =>
          snapshot[key] is! List ||
          !(snapshot[key] as List).every((row) => row is Map),
    )) {
      throw ApiException('校准观测列表无效', code: 'INVALID_RESPONSE');
    }
    if (snapshot['method_version'] is! String ||
        snapshot['period_start'] is! String ||
        snapshot['period_end'] is! String ||
        snapshot
            .rows('daily_intake')
            .any(
              (row) =>
                  row['local_date'] is! String ||
                  !row.containsKey('kcal') ||
                  row['kcal'] != null &&
                      (row['kcal'] is! num || !(row['kcal'] as num).isFinite),
            ) ||
        snapshot
            .rows('used_measurements')
            .any(
              (row) =>
                  row['local_date'] is! String ||
                  row['measured_at'] is! String ||
                  row['weight_kg'] is! num ||
                  row['body_fat_pct'] is! num ||
                  row['source_type'] is! String ||
                  !(row['weight_kg'] as num).isFinite ||
                  !(row['body_fat_pct'] as num).isFinite,
            ) ||
        snapshot
            .rows('unused_measurements')
            .any((row) => row['reason'] is! String)) {
      throw ApiException('校准观测数据无效', code: 'INVALID_RESPONSE');
    }
    if (snapshot['result'] != null) {
      if (snapshot['result'] is! Map ||
          [
            'tdee_kcal',
            'mean_intake_kcal',
            'paired_days',
            'weight_kg_per_week',
            'stored_energy_kcal_per_day',
            'fit_slope_se_kcal_per_day',
          ].any(
            (key) =>
                snapshot.obj('result')[key] is! num ||
                !(snapshot.obj('result')[key] as num).isFinite,
          )) {
        throw ApiException('校准计算结果无效', code: 'INVALID_RESPONSE');
      }
    }
    for (final row in [
      ...snapshot.rows('used_measurements'),
      ...snapshot.rows('unused_measurements'),
    ]) {
      final source = row['body_fat_source'];
      if (source != null &&
          (source is! Map<String, dynamic> ||
              [
                'field_event_id',
                'sample_id',
                'verification',
              ].any((key) => source[key] is! String) ||
              source['measured_at'] != null &&
                  source['measured_at'] is! String)) {
        throw ApiException('设备体脂来源响应无效', code: 'INVALID_RESPONSE');
      }
    }
  }

  Future<void> preview(String actionName) async {
    final app = AppScope.of(context);
    final body = <String, dynamic>{
      'version': state!.obj('metabolism')['version'],
      'action': actionName,
      if (actionName == 'calibrate') ...{
        'days': days,
        'intake_complete': intakeComplete,
        'measurements_reviewed': reviewed,
      },
    };
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result = await app.api.post(
        '/metabolism/calibrations/preview',
        body,
      );
      if (!mounted) return;
      if (result['action'] != actionName ||
          result['can_apply'] is! bool ||
          result['missing_fields'] is! List ||
          !(result['missing_fields'] as List).every((item) => item is String) ||
          result['input_fingerprint'] is! String ||
          !RegExp(r'^[0-9a-f]{64}$').hasMatch(result['input_fingerprint']) ||
          !result.containsKey('proposed_target') ||
          result['proposed_target'] != null &&
              result['proposed_target'] is! Map ||
          result['current_target'] != null &&
              result['current_target'] is! Map) {
        throw ApiException('校准预览响应无效', code: 'INVALID_RESPONSE');
      }
      if (actionName == 'calibrate') {
        if (result['snapshot'] is! Map) {
          throw ApiException('校准预览缺少观测数据', code: 'INVALID_RESPONSE');
        }
        validateSnapshot(result.obj('snapshot'));
      }
      final target = result.obj('proposed_target');
      if (target.isNotEmpty &&
          [
            'bmr_kcal',
            'tdee_kcal',
            'target_kcal',
            'carb_g',
            'protein_g',
            'fat_g',
            'fiber_g',
            'water_ml',
          ].any(
            (key) => target[key] is! num || !(target[key] as num).isFinite,
          )) {
        throw ApiException('拟议目标缺少有效数值', code: 'INVALID_RESPONSE');
      }
      if (target.isNotEmpty &&
          (result['inputs'] is! Map ||
              result.obj('inputs')['calorie_adjustment_kcal'] is! num ||
              !(result.obj('inputs')['calorie_adjustment_kcal'] as num)
                  .isFinite ||
              result.obj('inputs')['custom_calorie_adjustment'] is! bool ||
              !targetAllocationLabels.containsKey(target['allocation_basis']) ||
              target['automatic_floor_applied'] is! bool)) {
        throw ApiException('拟议目标缺少有效分配依据', code: 'INVALID_RESPONSE');
      }
      if (result['can_apply'] == true &&
          actionName == 'calibrate' &&
          (target.isEmpty ||
              result.obj('snapshot').obj('result').isEmpty ||
              result.obj('snapshot').obj('result').n('tdee_kcal') <= 0)) {
        throw ApiException('校准预览没有可采用的目标', code: 'INVALID_RESPONSE');
      }
      setState(() => proposal = result);
      if (result['can_apply'] != true) return;
      final observed = result.obj('snapshot'),
          estimate = observed.obj('result');
      final explanation = actionName == 'calibrate'
          ? '窗口 ${observed['period_start']} 至 ${observed['period_end']}\n'
                '配对测量 ${estimate['paired_days']} 天；未采用 ${observed.rows('unused_measurements').length} 条。\n'
                '已记平均摄入 ${estimate['mean_intake_kcal']} kcal/日\n'
                '体重趋势 ${estimate['weight_kg_per_week']} kg/周\n'
                '估算观测期平均消耗 ${estimate['tdee_kcal']} kcal/日\n'
                '这是粗略观测估算；漏记、体液变化和体脂仪偏差会影响结果。不是未来体重预测。\n'
                '确认后使用该窗口的固定估算，后续新记录不会自动重算此校准，可主动重新校准。\n'
          : '恢复使用当前 BMR × 档案活动系数/自定义系数。历史校准记录保留。\n';
      final targets = target.isEmpty
          ? '本次仅切换计算来源，仍缺少${(result['missing_fields'] as List).join('、')}；不生成新目标。'
          : '当前摄入目标 ${display(result.obj('current_target')['kcal'], 1)} kcal\n'
                '计划日期 ${result.obj('inputs')['goal_target_date'] ?? '未设置'} · ${result.obj('inputs')['custom_calorie_adjustment'] == true ? '手工' : '默认'}热量调整 ${result.obj('inputs')['calorie_adjustment_kcal']} kcal/日\n'
                '新 BMR ${target['bmr_kcal']} kcal · TDEE ${target['tdee_kcal']} kcal\n'
                '新摄入目标 ${target['target_kcal']} kcal\n'
                '碳水 ${target['carb_g']} g · 蛋白质 ${target['protein_g']} g · 脂肪 ${target['fat_g']} g\n'
                '饮水 ${target['water_ml']} ml · 纤维 ${target['fiber_g']} g\n'
                '${targetAllocationLabels[target['allocation_basis']]}\n'
                '${target['automatic_floor_applied'] == true && target['allocation_basis'] == 'automatic' ? '自动摄入目标采用既有产品下限 1200 kcal；这不代表个体医学安全评估。\n' : ''}'
                '当前手工营养锁定继续生效。';
      setState(() => confirming = true);
      final accepted = await confirm(
        context,
        actionName == 'calibrate' ? '采用观测期校准？' : '恢复活动系数估算？',
        explanation + targets,
        label: '确认采用',
      );
      if (!mounted) return;
      setState(() => confirming = false);
      if (!accepted) return;
      setState(() => submitting = true);
      await app.api.post('/metabolism/calibrations', {
        ...body,
        'preview_fingerprint': result['input_fingerprint'],
      });
      app.refresh();
      if (mounted) {
        setState(() => submitting = false);
        message(context, '计算来源已更新');
        await load();
      }
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
          submitting = false;
          confirming = false;
        });
      }
    }
  }

  Future<void> showDetail(String id) async {
    final api = AppScope.of(context).api;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final detail = await api.get('/metabolism/calibrations/$id');
      if (!mounted) return;
      if (detail['snapshot'] is! Map) {
        throw ApiException('历史校准缺少观测快照', code: 'INVALID_RESPONSE');
      }
      final snapshot = detail.obj('snapshot');
      validateSnapshot(snapshot);
      setState(() {
        busy = false;
        confirming = true;
      });
      await showModalBottomSheet(
        context: context,
        isScrollControlled: true,
        useSafeArea: true,
        builder: (_) => FractionallySizedBox(
          heightFactor: 0.9,
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(20),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                section('历史校准依据'),
                note('以下为当时确认的只读快照，不会随当前记录改变。'),
                evidence(snapshot),
              ],
            ),
          ),
        ),
      );
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
          confirming = false;
        });
      }
    }
  }

  Widget evidence(Json snapshot) {
    final estimate = snapshot.obj('result');
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        note(
          '观测 ${snapshot['period_start']} 至 ${snapshot['period_end']} · ${snapshot['timezone'] ?? '未记录时区'}',
        ),
        note('体重与体脂的两组分储能趋势 · 方法版本 ${snapshot['method_version']}'),
        if (estimate.isNotEmpty) ...[
          Text(
            '观测期平均消耗 ${estimate['tdee_kcal']} kcal/日',
            style: const TextStyle(fontWeight: FontWeight.w700),
          ),
          note(
            '平均已记摄入 ${estimate['mean_intake_kcal']} kcal/日；体重趋势 ${estimate['weight_kg_per_week']} kg/周。',
          ),
          note(
            '储能变化 ${estimate['stored_energy_kcal_per_day']} kcal/日；拟合斜率标准误 ${estimate['fit_slope_se_kcal_per_day']} kcal/日。此误差仅描述拟合波动，未涵盖漏记、体液和仪器系统误差。',
          ),
        ],
        ExpansionTile(
          title: const Text('逐日实吃覆盖'),
          children: [
            for (final row in snapshot.rows('daily_intake'))
              ListTile(
                title: Text(row.s('local_date')),
                subtitle: Text(
                  row['kcal'] == null
                      ? '未知：没有实吃记录'
                      : '${row['kcal']} kcal（已记录值）',
                ),
              ),
          ],
        ),
        ExpansionTile(
          title: Text('采用测量 ${snapshot.rows('used_measurements').length} 条'),
          children: [
            for (final row in snapshot.rows('used_measurements'))
              ListTile(
                title: Text(
                  '${row['local_date']} · ${row['weight_kg']} kg / ${row['body_fat_pct']}%',
                ),
                subtitle: Text(
                  '${measurementSourceNames[row['source_type']] ?? row['source_type']} · ${row['measured_at']}'
                  '${row['body_fat_source'] == null ? '' : '\n体脂测量时刻：${row.obj('body_fat_source')['measured_at'] ?? '未核实'}'}',
                ),
              ),
          ],
        ),
        ExpansionTile(
          title: Text('未采用测量 ${snapshot.rows('unused_measurements').length} 条'),
          children: [
            for (final row in snapshot.rows('unused_measurements'))
              ListTile(
                title: Text(row.s('reason')),
                subtitle: Text(
                  '${row['measured_at'] ?? '时间未核实'} · ${measurementSourceNames[row['source_type']] ?? row['source_type'] ?? '来源未核实'}'
                  '${row['body_fat_source'] == null ? '' : '\n体脂测量时刻：${row.obj('body_fat_source')['measured_at'] ?? '未核实'}'}',
                ),
              ),
          ],
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final mode = state?.obj('metabolism').s('tdee_method'),
        active = state?.obj('calibration') ?? <String, dynamic>{};
    return PopScope(
      canPop: !submitting,
      child: Scaffold(
        appBar: AppBar(title: const Text('14–28 天趋势校准')),
        body: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(20, 12, 20, 96),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (busy && !confirming) const LinearProgressIndicator(),
              if (error != null) note(error!, color: P.red),
              TextButton(
                onPressed: busy ? null : load,
                child: const Text('重新读取状态（保留选择）'),
              ),
              if (state != null) ...[
                Panel(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      section('当前 TDEE 来源'),
                      Text(
                        mode == 'trend'
                            ? active.isEmpty
                                  ? '原校准已清除，需重新选择来源'
                                  : '观测期校准 ${active['tdee_kcal']} kcal/日'
                            : 'BMR × 活动系数估算',
                      ),
                      if (active.isNotEmpty)
                        note(
                          '${active['period_start']} 至 ${active['period_end']} · 创建 ${active['created_at']}',
                        ),
                      if (mode == 'trend')
                        TextButton(
                          onPressed: busy
                              ? null
                              : () => preview('use_activity_factor'),
                          child: const Text('恢复活动系数估算'),
                        ),
                    ],
                  ),
                ),
                Panel(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      section('观测窗口与数据复核'),
                      note('窗口截至档案时区的昨天，不使用尚未结束的今天。每日采用最后一次测量；同次体重与体脂才参与储能拟合。'),
                      DropdownButtonFormField<int>(
                        key: ValueKey('window-$days'),
                        initialValue: days,
                        isExpanded: true,
                        decoration: const InputDecoration(labelText: '观测天数'),
                        items: [
                          for (var value = 14; value <= 28; value++)
                            DropdownMenuItem(
                              value: value,
                              child: Text('$value 天'),
                            ),
                        ],
                        onChanged: busy
                            ? null
                            : (value) => setState(() {
                                days = value!;
                                proposal = null;
                              }),
                      ),
                      note(
                        '需要每天有实吃记录，空白日为未知；至少 7 个不同日期的体重/体脂测量，首末 3 天各一次。这是数据覆盖规则，不是精度保证。',
                      ),
                      CheckboxListTile(
                        contentPadding: EdgeInsets.zero,
                        value: intakeComplete,
                        title: const Text('我确认每天的全部实吃摄入均已完整记录'),
                        onChanged: busy
                            ? null
                            : (value) => setState(() {
                                intakeComplete = value!;
                                proposal = null;
                              }),
                      ),
                      CheckboxListTile(
                        contentPadding: EdgeInsets.zero,
                        value: reviewed,
                        title: const Text('我已复核测量时间、来源和明显异常'),
                        onChanged: busy
                            ? null
                            : (value) => setState(() {
                                reviewed = value!;
                                proposal = null;
                              }),
                      ),
                      note(
                        '先不勾选也可预览覆盖情况。体液波动与体脂仪误差会影响估算，不能把短期变化全部视为脂肪；不适用人群仍不能采用自动目标。',
                      ),
                      action(
                        '预览观测校准',
                        busy ? null : () => preview('calibrate'),
                      ),
                    ],
                  ),
                ),
                if (proposal != null)
                  Panel(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        section('本次预览'),
                        if (proposal!['can_apply'] != true)
                          note(
                            '暂不能采用：${(proposal!['missing_fields'] as List).join('；')}',
                            color: P.red,
                          ),
                        if (proposal!['snapshot'] != null)
                          evidence(proposal!.obj('snapshot')),
                      ],
                    ),
                  ),
                section('最近 20 次校准'),
                for (final row in state!.rows('items'))
                  Panel(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text('${row['period_start']} 至 ${row['period_end']}'),
                        note(
                          '${row['tdee_kcal']} kcal/日 · ${row['created_at']}',
                        ),
                        TextButton(
                          onPressed: busy
                              ? null
                              : () => showDetail(row.s('id')),
                          child: const Text('查看当时依据'),
                        ),
                      ],
                    ),
                  ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}
