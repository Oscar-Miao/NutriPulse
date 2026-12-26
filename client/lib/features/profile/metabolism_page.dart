import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

const targetLabels = {
  'kcal': '总热量 kcal',
  'carb_g': '碳水 g',
  'protein_g': '蛋白质 g',
  'fat_g': '脂肪 g',
  'fiber_g': '膳食纤维 g',
  'water_ml': '饮水 ml',
};

const eligibilityLabels = {
  'unknown': '尚未确认 / 不确定',
  'eligible': '确认以上情况均不适用',
  'pregnancy_lactation': '目前处于孕哺期',
  'special_condition': '有特殊疾病 / 需专业指导',
};

class MetabolismPage extends StatefulWidget {
  const MetabolismPage({super.key});
  @override
  State<MetabolismPage> createState() => _MetabolismPageState();
}

class _MetabolismPageState extends State<MetabolismPage> {
  final form = GlobalKey<FormState>();
  final controls = {
    for (final key in [
      'manual_bmr_kcal',
      'activity_factor_override',
      ...targetLabels.keys,
    ])
      key: TextEditingController(),
  };
  Json? data;
  String method = 'mifflin';
  String eligibility = 'unknown';
  String? version, error;
  bool busy = false, submitting = false, started = false, confirming = false;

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
    for (final control in controls.values) {
      control.dispose();
    }
    super.dispose();
  }

  void adopt(Json state) {
    final settings = state.obj('metabolism');
    if (!['mifflin', 'manual'].contains(settings['bmr_method']) ||
        settings['version'] is! String ||
        !['activity', 'trend'].contains(settings['tdee_method']) ||
        !eligibilityLabels.containsKey(settings['target_eligibility'])) {
      throw ApiException('云端服务未返回有效的代谢设置', code: 'INVALID_RESPONSE');
    }
    final values = {
      'manual_bmr_kcal': settings['manual_bmr_kcal'],
      'activity_factor_override': settings['activity_factor_override'],
      ...settings.obj('locked_fields'),
    };
    if (settings
        .obj('locked_fields')
        .keys
        .any((key) => !targetLabels.containsKey(key))) {
      throw ApiException('云端服务返回了当前客户端不支持的锁定字段', code: 'INVALID_RESPONSE');
    }
    for (final value in values.values) {
      if (value != null && value is! num) {
        throw ApiException('代谢设置中存在无效数值', code: 'INVALID_RESPONSE');
      }
    }
    for (final entry in controls.entries) {
      entry.value.text = values[entry.key]?.toString() ?? '';
    }
    data = state;
    method = settings['bmr_method'] as String;
    eligibility = settings['target_eligibility'] as String;
    version = settings['version'] as String;
  }

  Future<void> load() async {
    final app = AppScope.of(context);
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result = await app.api.get('/profile');
      if (mounted) setState(() => adopt(result));
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> reload() async {
    if (data != null && !await confirm(context, '重新读取代谢设置？', '当前未保存的输入将被替换。')) {
      return;
    }
    if (mounted) await load();
  }

  Future<void> preview() async {
    if (!form.currentState!.validate()) return;
    final app = AppScope.of(context);
    final body = <String, dynamic>{
      'version': version,
      'bmr_method': method,
      'target_eligibility': eligibility,
      'manual_bmr_kcal': method == 'manual'
          ? double.parse(controls['manual_bmr_kcal']!.text)
          : null,
      'activity_factor_override':
          controls['activity_factor_override']!.text.trim().isEmpty
          ? null
          : double.parse(controls['activity_factor_override']!.text),
      'locked_fields': {
        for (final key in targetLabels.keys)
          if (controls[key]!.text.trim().isNotEmpty)
            key: key == 'water_ml'
                ? num.parse(controls[key]!.text).toInt()
                : double.parse(controls[key]!.text),
      },
    };
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final proposal = await app.api.post('/metabolism/preview', body);
      if (!mounted) return;
      if (proposal['can_save'] is! bool ||
          proposal['missing_fields'] is! List ||
          proposal['input_fingerprint'] is! String ||
          !RegExp(
            r'^[0-9a-f]{64}$',
          ).hasMatch(proposal['input_fingerprint'] as String) ||
          !proposal.containsKey('proposed_target') ||
          proposal['inputs'] is! Map ||
          proposal['proposed_target'] != null &&
              proposal['proposed_target'] is! Map) {
        throw ApiException('云端服务未返回有效的目标预览', code: 'INVALID_RESPONSE');
      }
      if (proposal['can_save'] != true) {
        throw ApiException(
          '还缺少${(proposal['missing_fields'] as List).join('、')}；现有目标未改变。',
        );
      }
      final target = proposal.obj('proposed_target');
      final inputs = proposal.obj('inputs');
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
        throw ApiException('目标预览缺少有效数值', code: 'INVALID_RESPONSE');
      }
      if (target.isNotEmpty &&
          (!goalNames.containsKey(inputs['goal_type']) ||
              inputs['calorie_adjustment_kcal'] is! num ||
              !(inputs['calorie_adjustment_kcal'] as num).isFinite ||
              inputs['custom_calorie_adjustment'] is! bool ||
              inputs['activity_factor'] is! num ||
              !['activity', 'trend'].contains(inputs['tdee_method']) ||
              inputs['tdee_method'] == 'trend' &&
                  (inputs['calibrated_tdee_kcal'] is! num ||
                      inputs['calibration_period_start'] is! String ||
                      inputs['calibration_period_end'] is! String) ||
              !targetAllocationLabels.containsKey(
                target['allocation_basis'],
              ))) {
        throw ApiException('目标预览缺少有效计算来源', code: 'INVALID_RESPONSE');
      }
      final basis = targetAllocationLabels[target['allocation_basis']];
      final summary = target.isEmpty
          ? eligibility != 'eligible'
                ? '适用范围：${eligibilityLabels[eligibility]}。\n'
                      '本次不生成自动目标，已有自动目标从今天起暂停用于饮食预算和统计目标。历史计算记录及手工账本保留。\n'
                      '重新启用时仍需预览确认。'
                : '设置会保存；还缺少${(proposal['missing_fields'] as List).join('、')}，本次不生成营养目标。'
          : '阶段：${goalNames[proposal.obj('inputs').s('goal_type')]}\n'
                '计划日期 ${inputs['goal_target_date'] ?? '未设置'} · ${inputs['custom_calorie_adjustment'] == true ? '手工' : '默认'}热量调整 ${inputs['calorie_adjustment_kcal']} kcal/日\n'
                'BMR 来源：${method == 'manual' ? '手工输入' : '公式估算'}\n'
                '${inputs['tdee_method'] == 'trend' ? 'TDEE 来源：${inputs['calibration_period_start']} 至 ${inputs['calibration_period_end']} 的已确认观测校准' : 'TDEE 来源：BMR × 活动系数 ${inputs['activity_factor']}'}\n'
                'BMR ${target['bmr_kcal']} kcal · TDEE ${target['tdee_kcal']} kcal\n'
                '当前摄入目标 ${display(proposal.obj('current_target')['kcal'], 1)} kcal\n'
                '新摄入目标 ${target['target_kcal']} kcal\n'
                '${targetLabels.entries.map((entry) => '${entry.value}：${target[entry.key == 'kcal' ? 'target_kcal' : entry.key]}').join('；')}\n'
                '$basis\n'
                '${target['automatic_floor_applied'] == true && target['allocation_basis'] == 'automatic' ? '自动目标采用既有产品下限 1200 kcal；该规则不代表个体医学安全评估。\n' : ''}'
                '手工锁定字段会在后续测量和阶段切换时保留；清空锁定输入可恢复自动分配。';
      setState(() => confirming = true);
      final accepted = await confirm(
        context,
        '确认代谢与营养目标？',
        summary,
        label: '确认保存',
      );
      if (!mounted) return;
      setState(() => confirming = false);
      if (!accepted) return;
      setState(() => submitting = true);
      final saved = await app.api.put('/metabolism', {
        ...body,
        'preview_fingerprint': proposal['input_fingerprint'],
      });
      if (mounted) {
        setState(() => adopt(saved));
        message(context, '代谢设置已保存');
      }
      app.refresh();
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

  Widget numberInput(
    String key,
    String label, {
    bool required = false,
    bool positive = false,
    bool integer = false,
    double minimum = 0,
    double maximum = 1000000,
  }) => Padding(
    padding: const EdgeInsets.only(top: 12),
    child: TextFormField(
      key: ValueKey(key),
      controller: controls[key],
      readOnly: busy,
      decoration: InputDecoration(labelText: label),
      keyboardType: const TextInputType.numberWithOptions(decimal: true),
      validator: (raw) {
        if (raw!.trim().isEmpty) return required ? '请填写$label' : null;
        final value = num.tryParse(raw.trim());
        if (value == null ||
            !value.isFinite ||
            (integer && value != value.roundToDouble())) {
          return integer ? '请输入整数' : '请输入有效数字';
        }
        if (value < minimum || value > maximum || (positive && value <= 0)) {
          return '请输入${positive ? '大于零且' : ''}在 $minimum–$maximum 内的数值';
        }
        return null;
      },
    ),
  );

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !submitting,
    child: Scaffold(
      appBar: AppBar(title: const Text('代谢与营养目标')),
      body: Form(
        key: form,
        child: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(20, 12, 20, 96),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (busy && !confirming) const LinearProgressIndicator(),
              if (error != null) note(error!, color: P.red),
              if (data != null) ...[
                Panel(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      section('自动目标适用范围'),
                      note('以下情况不提供自动目标：未成年、孕哺期、特殊疾病或需要专业营养指导。成年范围由生日另行检查。'),
                      DropdownButtonFormField<String>(
                        key: ValueKey('eligibility-$eligibility'),
                        initialValue: eligibility,
                        isExpanded: true,
                        decoration: const InputDecoration(labelText: '当前情况'),
                        items: [
                          for (final entry in eligibilityLabels.entries)
                            DropdownMenuItem(
                              value: entry.key,
                              child: Text(
                                entry.value,
                                maxLines: 2,
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                        ],
                        onChanged: busy
                            ? null
                            : (value) => setState(() => eligibility = value!),
                      ),
                      note(
                        '未确认或不适用时，暂停自动目标、热量预算与自动饮食方案；仍可手工记账和查看历史。该说明来自你的填报，不是医学适用性评估。',
                      ),
                      note(
                        '最近确认 ${data!.obj('metabolism')['target_eligibility_checked_at'] ?? '未确认'}',
                      ),
                    ],
                  ),
                ),
                Panel(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      section('BMR 与活动系数'),
                      if (data!.obj('metabolism')['tdee_method'] == 'trend')
                        note(
                          data!.obj('calibration').isEmpty
                              ? '原校准数据已清除，当前没有可生效的校准。请在个人页“趋势校准”中重新校准或明确恢复活动系数估算。'
                              : '当前 TDEE 来源是观测校准；这里修改活动系数不会改动已确认的观测期值。可在个人页“趋势校准”中明确恢复活动系数估算。',
                        ),
                      DropdownButtonFormField<String>(
                        isExpanded: true,
                        key: ValueKey('method-$method'),
                        initialValue: method,
                        decoration: const InputDecoration(labelText: 'BMR 来源'),
                        items: const [
                          DropdownMenuItem(
                            value: 'mifflin',
                            child: Text(
                              'Mifflin–St Jeor 公式估算',
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                          DropdownMenuItem(
                            value: 'manual',
                            child: Text('手工 BMR'),
                          ),
                        ],
                        onChanged: busy
                            ? null
                            : (value) => setState(() => method = value!),
                      ),
                      if (method == 'manual')
                        numberInput(
                          'manual_bmr_kcal',
                          '手工 BMR kcal',
                          required: true,
                          positive: true,
                        ),
                      numberInput(
                        'activity_factor_override',
                        '自定义活动系数（留空用档案等级）',
                        minimum: 1,
                        maximum: 5,
                      ),
                      note('BMR 和活动系数只提供估算。手工模式不要求补填公式性别、身高和体重，仍需出生日期确认成年范围。'),
                      if (method == 'mifflin')
                        note(
                          '公式：10 × 体重 kg + 6.25 × 身高 cm − 5 × 年龄，男性公式再加 5，女性公式减 161。',
                        ),
                    ],
                  ),
                ),
                Panel(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      section('手工锁定目标'),
                      note('填写即锁定；留空则自动计算。未锁定的宏量按阶段比例分配剩余供能，不会修改已锁定值。'),
                      for (final entry in targetLabels.entries)
                        numberInput(
                          entry.key,
                          '${entry.value}（空白=自动）',
                          positive: ['kcal', 'water_ml'].contains(entry.key),
                          integer: entry.key == 'water_ml',
                        ),
                    ],
                  ),
                ),
                note('这些数值未经过个体适用性评估。孕哺期或特殊疾病不适用自动目标，请按专业指导处理。'),
                action(busy ? '处理中…' : '预览变更', busy ? null : preview),
              ],
              TextButton(
                onPressed: busy ? null : reload,
                child: const Text('重新读取并替换输入'),
              ),
            ],
          ),
        ),
      ),
    ),
  );
}
