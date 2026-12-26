import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

const goalAdjustmentHints = {
  'fat_loss': '默认 -400 kcal/日，阶段建议 -500 至 -300。',
  'maintenance': '默认 0 kcal/日。',
  'muscle_gain': '默认 +250 kcal/日，阶段建议 +200 至 +300。',
  'recovery': '默认 0 kcal/日，不提供医疗康复处方。',
};

class GoalPage extends StatefulWidget {
  final String? initialGoalType;
  const GoalPage({super.key, this.initialGoalType});
  @override
  State<GoalPage> createState() => _GoalPageState();
}

class _GoalPageState extends State<GoalPage> {
  final form = GlobalKey<FormState>();
  final weight = TextEditingController(),
      targetDate = TextEditingController(),
      adjustment = TextEditingController();
  Json? state, proposal;
  String? goalType, error;
  bool started = false,
      initialized = false,
      busy = false,
      submitting = false,
      confirming = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!started) {
      started = true;
      load();
    }
  }

  @override
  void dispose() {
    weight.dispose();
    targetDate.dispose();
    adjustment.dispose();
    super.dispose();
  }

  Future<void> load() async {
    final api = AppScope.of(context).api;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result = await api.get('/profile');
      if (!mounted) return;
      if (result['profile'] is! Map ||
          result.obj('profile')['timezone'] is! String ||
          result['goal'] != null && result['goal'] is! Map) {
        throw ApiException('目标资料响应无效', code: 'INVALID_RESPONSE');
      }
      final current = result.obj('goal');
      if (current.isNotEmpty &&
          (!goalNames.containsKey(current['goal_type']) ||
              current['target_date'] != null &&
                  current['target_date'] is! String ||
              ['target_weight_kg', 'calorie_adjustment_override'].any(
                (key) =>
                    current[key] != null &&
                    (current[key] is! num || !(current[key] as num).isFinite),
              ))) {
        throw ApiException('当前阶段详情无效', code: 'INVALID_RESPONSE');
      }
      if (!initialized) {
        goalType = widget.initialGoalType ?? current['goal_type'];
        if (goalType == current['goal_type']) {
          weight.text = current['target_weight_kg']?.toString() ?? '';
          targetDate.text = current['target_date']?.toString() ?? '';
          adjustment.text =
              current['calorie_adjustment_override']?.toString() ?? '';
        }
        initialized = true;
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

  String? validateNumber(
    String? text,
    String label,
    double minimum,
    double maximum,
  ) {
    final value = text!.trim();
    if (value.isEmpty) return null;
    final parsed = double.tryParse(value);
    if (parsed == null ||
        !parsed.isFinite ||
        parsed < minimum ||
        parsed > maximum) {
      return '$label需为 $minimum 至 $maximum 的数字';
    }
    return null;
  }

  String? validateDate(String? text) {
    final value = text!.trim();
    if (value.isEmpty) return null;
    final parsed = DateTime.tryParse(value);
    if (!RegExp(r'^\d{4}-\d{2}-\d{2}$').hasMatch(value) ||
        parsed == null ||
        parsed.year < 1 ||
        dayString(parsed) != value) {
      return '请输入有效的 YYYY-MM-DD 日期';
    }
    return null;
  }

  Future<void> preview() async {
    if (!form.currentState!.validate()) return;
    final app = AppScope.of(context);
    final body = <String, dynamic>{
      'goal_type': goalType,
      'target_weight_kg': weight.text.trim().isEmpty
          ? null
          : double.parse(weight.text.trim()),
      'target_date': targetDate.text.trim().isEmpty
          ? null
          : targetDate.text.trim(),
      'calorie_adjustment_override': adjustment.text.trim().isEmpty
          ? null
          : double.parse(adjustment.text.trim()),
    };
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result = await app.api.post('/goals/preview', body);
      if (!mounted) return;
      if ([
            'goal_type',
            'target_weight_kg',
            'target_date',
            'calorie_adjustment_override',
          ].any(
            (key) => !result.containsKey(key) || result[key] != body[key],
          ) ||
          result['can_activate'] is! bool ||
          result['ready'] is! bool ||
          ['missing_fields', 'warnings'].any(
            (key) =>
                result[key] is! List ||
                !(result[key] as List).every((item) => item is String),
          ) ||
          result['input_fingerprint'] is! String ||
          !RegExp(r'^[0-9a-f]{64}$').hasMatch(result['input_fingerprint']) ||
          result['inputs'] is! Map ||
          !result.containsKey('proposed_target') ||
          result['proposed_target'] != null &&
              result['proposed_target'] is! Map ||
          result['current_target'] != null &&
              result['current_target'] is! Map) {
        throw ApiException('目标预览响应无效', code: 'INVALID_RESPONSE');
      }
      final inputs = result.obj('inputs'),
          target = result.obj('proposed_target');
      if (inputs['calorie_adjustment_kcal'] is! num ||
          !(inputs['calorie_adjustment_kcal'] as num).isFinite ||
          inputs['custom_calorie_adjustment'] is! bool ||
          !['activity', 'trend'].contains(inputs['tdee_method']) ||
          inputs['tdee_method'] == 'trend' &&
              (inputs['calibration_period_start'] is! String ||
                  inputs['calibration_period_end'] is! String) ||
          target.isNotEmpty &&
              ([
                    'bmr_kcal',
                    'tdee_kcal',
                    'target_kcal',
                    'carb_g',
                    'protein_g',
                    'fat_g',
                    'fiber_g',
                    'water_ml',
                  ].any(
                    (key) =>
                        target[key] is! num || !(target[key] as num).isFinite,
                  ) ||
                  !targetAllocationLabels.containsKey(
                    target['allocation_basis'],
                  ) ||
                  target['automatic_floor_applied'] is! bool) ||
          result['ready'] == true && target.isEmpty) {
        throw ApiException('目标计算依据或数值无效', code: 'INVALID_RESPONSE');
      }
      setState(() => proposal = result);
      if (result['can_activate'] != true) return;
      final source = inputs['tdee_method'] == 'trend'
          ? 'TDEE 使用 ${inputs['calibration_period_start']} 至 ${inputs['calibration_period_end']} 的固定观测校准。'
          : 'TDEE 使用当前 BMR × 活动系数估算。';
      final details =
          '目标体重 ${body['target_weight_kg'] ?? '未设置'} kg\n'
          '计划日期 ${body['target_date'] ?? '未设置'}（不保证按期达标，不自动终止目标）\n'
          '${inputs['custom_calorie_adjustment'] == true ? '手工' : '默认'}热量调整 ${inputs['calorie_adjustment_kcal']} kcal/日\n';
      final targetText = target.isEmpty
          ? '还缺少 ${(result['missing_fields'] as List).join('、')}；仅选择阶段，当前不生成新摄入目标。'
          : '当前目标 ${display(result.obj('current_target')['kcal'])} kcal\n'
                'BMR ${target['bmr_kcal']} · TDEE ${target['tdee_kcal']} kcal\n'
                '拟议目标 ${target['target_kcal']} kcal\n'
                '碳水 ${target['carb_g']} g · 蛋白 ${target['protein_g']} g · 脂肪 ${target['fat_g']} g\n'
                '饮水 ${target['water_ml']} ml · 纤维 ${target['fiber_g']} g\n'
                '${targetAllocationLabels[target['allocation_basis']]}';
      setState(() => confirming = true);
      final accepted = await confirm(
        context,
        '采用${goalNames[goalType]}目标？',
        '$details$source\n$targetText\n${(result['warnings'] as List).join('\n')}',
        label: '确认采用',
      );
      if (!mounted) return;
      setState(() => confirming = false);
      if (!accepted) return;
      setState(() => submitting = true);
      await app.api.post('/goals', {
        ...body,
        'preview_fingerprint': result['input_fingerprint'],
      });
      app.refresh();
      if (mounted) {
        setState(() => submitting = false);
        message(context, '阶段目标已更新');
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

  @override
  Widget build(BuildContext context) {
    final current = state?.obj('goal') ?? <String, dynamic>{};
    return PopScope(
      canPop: !submitting,
      child: Scaffold(
        appBar: AppBar(title: const Text('阶段目标详情')),
        body: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(20, 12, 20, 96),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (busy && !confirming) const LinearProgressIndicator(),
              if (error != null) note(error!, color: P.red),
              TextButton(
                onPressed: busy ? null : load,
                child: const Text('重新读取当前资料（保留输入）'),
              ),
              if (state != null) ...[
                note(
                  '当前阶段 ${goalNames[current['goal_type']] ?? '未设置'} · 档案时区 ${state!.obj('profile')['timezone']}',
                ),
                Form(
                  key: form,
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      DropdownButtonFormField<String>(
                        key: ValueKey(goalType),
                        initialValue: goalType,
                        isExpanded: true,
                        decoration: const InputDecoration(labelText: '阶段类型'),
                        items: goalNames.entries
                            .map(
                              (entry) => DropdownMenuItem(
                                value: entry.key,
                                child: Text(entry.value),
                              ),
                            )
                            .toList(),
                        onChanged: busy
                            ? null
                            : (value) => setState(() {
                                goalType = value;
                                proposal = null;
                              }),
                        validator: (value) => value == null ? '请选择阶段类型' : null,
                      ),
                      const SizedBox(height: 16),
                      TextFormField(
                        controller: weight,
                        enabled: !busy,
                        decoration: const InputDecoration(
                          labelText: '目标体重 kg（可不填）',
                        ),
                        keyboardType: const TextInputType.numberWithOptions(
                          decimal: true,
                        ),
                        validator: (value) =>
                            validateNumber(value, '目标体重', 25, 350),
                        onChanged: (_) => setState(() => proposal = null),
                      ),
                      const SizedBox(height: 16),
                      TextFormField(
                        controller: targetDate,
                        enabled: !busy,
                        decoration: InputDecoration(
                          labelText: '目标日期（可不填）',
                          hintText: 'YYYY-MM-DD',
                          suffixIcon: IconButton(
                            tooltip: '选择目标日期',
                            onPressed: busy
                                ? null
                                : () async {
                                    final now = userToday();
                                    final parsed = DateTime.tryParse(
                                      targetDate.text.trim(),
                                    );
                                    var initial =
                                        parsed ??
                                        now.add(const Duration(days: 60));
                                    if (initial.isBefore(now)) initial = now;
                                    final picked = await showDatePicker(
                                      context: context,
                                      initialDate: initial,
                                      firstDate: now,
                                      lastDate: DateTime(2100),
                                    );
                                    if (picked != null && mounted) {
                                      setState(() {
                                        targetDate.text = dayString(picked);
                                        proposal = null;
                                      });
                                    }
                                  },
                            icon: const Icon(
                              Icons.calendar_today_outlined,
                              size: 20,
                            ),
                          ),
                        ),
                        keyboardType: TextInputType.datetime,
                        validator: validateDate,
                        onChanged: (_) => setState(() => proposal = null),
                      ),
                      note(
                        '日期按档案时区校验，不可早于今天。只用于计划记录，不按期限反推热量或保证减重结果；到期不自动结束当前目标。',
                      ),
                      TextFormField(
                        controller: adjustment,
                        enabled: !busy,
                        decoration: const InputDecoration(
                          labelText: '热量调整 kcal/日（留空用阶段默认）',
                          hintText: '负数为减少，正数为增加',
                        ),
                        keyboardType: const TextInputType.numberWithOptions(
                          decimal: true,
                          signed: true,
                        ),
                        validator: (value) =>
                            validateNumber(value, '热量调整', -1000000, 1000000),
                        onChanged: (_) => setState(() => proposal = null),
                      ),
                      if (goalType != null)
                        note(goalAdjustmentHints[goalType]!),
                      note(
                        '调整范围仅作产品建议，不能替代个体安全评估。最终目标还受营养锁定及既有自动热量下限影响，保存前逐项展示。',
                      ),
                      action('预览阶段目标', busy ? null : preview),
                    ],
                  ),
                ),
                if (proposal != null && proposal!['can_activate'] != true)
                  note(
                    '暂不能采用：${(proposal!['missing_fields'] as List).join('；')}',
                    color: P.red,
                  ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}
