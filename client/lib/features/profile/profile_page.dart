import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';
import '../../ui/forms.dart';
import 'privacy_page.dart';
import 'metabolism_page.dart';
import 'measurements_page.dart';
import 'measurement_review.dart';
import 'calibration_page.dart';
import 'goal_page.dart';
import 'provenance_page.dart';
import 'diet_preferences_page.dart';
import 'avatar_page.dart';
import 'avatar_view.dart';
import 'device_body_history_page.dart';
import 'account_panel.dart';
import 'agent_memory_page.dart';
import '../../ui/snapshot_data.dart';

const activityNames = {
  'sedentary': '久坐',
  'light': '轻度活动',
  'moderate': '中等活动',
  'high': '高活动',
  'very_high': '极高活动',
};
const levelNames = {
  'beginner': '初学',
  'intermediate': '进阶',
  'advanced': '高阶',
  'recovery': '恢复期',
};

class ProfilePage extends StatelessWidget {
  const ProfilePage({super.key});
  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    Json decodeProfile(dynamic raw) {
      final data = object(raw);
      validateAvatar(data['avatar']);
      if (data['measurement_review'] != null) {
        validateMeasurementReview(data['measurement_review']);
      }
      return data;
    }

    return SnapshotData<Json>(
      page: 'profile',
      identity: 'profile',
      decode: decodeProfile,
      revision: app.revision,
      load: () async {
        final data = decodeProfile(
          await app.api.get('/profile?include_avatar=true'),
        );
        await validateAvatarPixels(data.obj('avatar'));
        return data;
      },
      builder: (data, readOnly) {
        final p = data.obj('profile'),
            m = data.obj('measurement'),
            t = data.obj('target'),
            training = data.obj('training');
        final inputs = t.obj('inputs');
        final locked = t.obj('locked_fields');
        String targetText(String key) =>
            locked.containsKey(key) ? '${t[key]}' : display(t[key]);
        return PageBody(
          readOnly: readOnly,
          refresh: () async => app.refresh(),
          children: [
            title('浏览', subtitle: '个人档案、偏好与健康类别'),
            Panel(
              child: Row(
                children: [
                  AvatarPicture(data: data.obj('avatar'), size: 54),
                  const SizedBox(width: 14),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          p.s('display_name'),
                          style: const TextStyle(
                            fontSize: 20,
                            fontWeight: FontWeight.w700,
                            letterSpacing: -0.3,
                          ),
                        ),
                        note(
                          '${goalNames[data.obj('goal').s('goal_type')] ?? '尚未设置目标'} · ${levelNames[training.s('level')] ?? '未设置训练水平'}',
                        ),
                      ],
                    ),
                  ),
                  IconButton(
                    tooltip: '管理头像',
                    icon: const Icon(Icons.edit_outlined, color: P.blue),
                    onPressed: () => Navigator.push(
                      context,
                      MaterialPageRoute(builder: (_) => const AvatarPage()),
                    ),
                  ),
                ],
              ),
            ),
            Panel(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  section(
                    '身体基础信息',
                    trailing: pill(
                      '编辑',
                      onTap: () =>
                          runTask(context, () => editProfile(context, data)),
                    ),
                  ),
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceAround,
                    children: [
                      Expanded(child: metric('身高', p['height_cm'], unit: 'cm')),
                      Expanded(
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Text(
                              activityNames[p.s('activity_level')] ?? '--',
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: const TextStyle(
                                fontSize: 18,
                                fontWeight: FontWeight.w700,
                                color: P.ink,
                              ),
                            ),
                            const SizedBox(height: 3),
                            const Text(
                              '日常活动',
                              style: TextStyle(
                                fontSize: 12,
                                color: P.secondary,
                              ),
                            ),
                          ],
                        ),
                      ),
                      Expanded(
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Text(
                              p['formula_sex'] == 'male'
                                  ? '男性'
                                  : p['formula_sex'] == 'female'
                                  ? '女性'
                                  : '未设置',
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: const TextStyle(
                                fontSize: 18,
                                fontWeight: FontWeight.w700,
                                color: P.ink,
                              ),
                            ),
                            const SizedBox(height: 3),
                            const Text(
                              '代谢公式',
                              style: TextStyle(
                                fontSize: 12,
                                color: P.secondary,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                  note('出生日期 ${p['birth_date'] ?? '未填写'}'),
                  note(
                    '职业活动 ${occupationActivityNames[p['occupation_activity']] ?? '未填写'} · 日常平均步数 ${p['average_steps_per_day'] ?? '未知'}（自填）',
                  ),
                  note(
                    p['activity_profile_source'] == 'user_reported'
                        ? '自填活动画像 · 更新 ${_fmtTimestamp(p['activity_profile_updated_at'])} · 版本 ${p['activity_profile_version']}；并非设备验证。'
                        : '活动画像来源未核实；既有活动等级不代表职业或步数已确认。',
                  ),
                ],
              ),
            ),
            Panel(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  section(
                    '体重与身体测量',
                    trailing: pill(
                      '记录',
                      color: P.blue,
                      onTap: () => Navigator.push(
                        context,
                        MaterialPageRoute(
                          builder: (_) => const MeasurementsPage(),
                        ),
                      ),
                    ),
                  ),
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceAround,
                    children: [
                      Expanded(
                        child: metric(
                          '体重',
                          m['weight_kg'],
                          unit: 'kg',
                          digits: 1,
                        ),
                      ),
                      Expanded(
                        child: metric(
                          '体脂率',
                          m['body_fat_pct'],
                          unit: '%',
                          digits: 1,
                        ),
                      ),
                      Expanded(
                        child: metric(
                          '腰围',
                          m['waist_cm'],
                          unit: 'cm',
                          digits: 1,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 6),
                  note('最近测量 ${_fmtTimestamp(m['measured_at'])}'),
                  if (data['measurement_time_status'] == 'unknown')
                    note(
                      '这条历史测量的时间未核实，不能确认它是最新测量，也不能用于自动估算；请补录带时区的实际测量。',
                      color: P.red,
                    ),
                  if (data['measurement_review'] != null)
                    MeasurementReview(data: data.obj('measurement_review')),
                  const SizedBox(height: 6),
                  action(
                    '记录测量 / 查看历史',
                    () => Navigator.push(
                      context,
                      MaterialPageRoute(
                        builder: (_) => const MeasurementsPage(),
                      ),
                    ),
                  ),
                ],
              ),
            ),
            section('阶段目标'),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: goalNames.entries
                  .map(
                    (e) => SizedBox(
                      width: (MediaQuery.sizeOf(context).width - 48) / 2,
                      child: Panel(
                        color: data.obj('goal').s('goal_type') == e.key
                            ? P.softGreen
                            : Colors.white,
                        child: InkWell(
                          onTap: () => Navigator.push(
                            context,
                            MaterialPageRoute(
                              builder: (_) => GoalPage(initialGoalType: e.key),
                            ),
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Icon(
                                e.key == 'muscle_gain'
                                    ? Icons.fitness_center
                                    : e.key == 'fat_loss'
                                    ? Icons.local_fire_department_outlined
                                    : Icons.favorite_outline,
                                color: P.deepGreen,
                              ),
                              const SizedBox(height: 7),
                              Text(
                                e.value,
                                style: const TextStyle(
                                  fontWeight: FontWeight.w700,
                                ),
                              ),
                              note(
                                e.key == 'fat_loss'
                                    ? '管理热量赤字'
                                    : e.key == 'muscle_gain'
                                    ? '支持训练与盈余'
                                    : e.key == 'recovery'
                                    ? '以恢复节奏为先'
                                    : '保持长期平衡',
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  )
                  .toList(),
            ),
            if (data.obj('goal').isNotEmpty)
              note(
                '目标体重 ${data.obj('goal')['target_weight_kg'] ?? '未设置'} kg · 计划日期 ${data.obj('goal')['target_date'] ?? '未设置'}\n'
                '热量调整 ${data.obj('goal')['calorie_adjustment_override'] == null ? '采用阶段默认' : '${data.obj('goal')['calorie_adjustment_override']} kcal/日（手工）'}；点击当前阶段可修改详情。',
              ),
            Panel(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Row(
                    children: [
                      Icon(Icons.bolt_rounded, size: 16, color: P.green),
                      SizedBox(width: 5),
                      Text(
                        '你的代谢与每日目标',
                        style: TextStyle(
                          color: P.green,
                          fontSize: 14,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 14),
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceAround,
                    children: [
                      Expanded(
                        child: metric(
                          'BMR · kcal',
                          t['bmr_kcal'],
                          color: P.ink,
                        ),
                      ),
                      Expanded(
                        child: metric(
                          'TDEE · kcal',
                          t['tdee_kcal'],
                          color: P.green,
                        ),
                      ),
                      Expanded(
                        child: metric('饮水 · ml', t['water_ml'], color: P.blue),
                      ),
                    ],
                  ),
                  const Padding(
                    padding: EdgeInsets.symmetric(vertical: 12),
                    child: Divider(height: 0.5, color: P.line),
                  ),
                  Text(
                    '每日摄入 ${targetText('kcal')} kcal',
                    style: const TextStyle(
                      color: P.ink,
                      fontWeight: FontWeight.w600,
                      fontSize: 15,
                    ),
                  ),
                  note(
                    '碳水 ${targetText('carb_g')}g · 蛋白 ${targetText('protein_g')}g · 脂肪 ${targetText('fat_g')}g',
                  ),
                  note(
                    t.isEmpty
                        ? '请在“代谢与营养目标”确认适用范围，并完善计算资料和阶段目标'
                        : '算法 ${t['algorithm_version'] ?? '服务端计算'} · 生效 ${t['effective_from']}',
                  ),
                  if (data.obj('metabolism').s('target_eligibility') !=
                      'eligible')
                    note(
                      '自动目标暂停：${eligibilityLabels[data.obj('metabolism').s('target_eligibility')] ?? '适用范围未确认'}。手工记账和历史记录仍可使用。',
                      color: P.red,
                    ),
                  if (t.obj('locked_fields').isNotEmpty)
                    note('含手工锁定目标，后续自动重算会保留锁定值。'),
                  if (data.obj('metabolism').s('tdee_method') == 'trend' &&
                      data.obj('calibration').isEmpty)
                    note(
                      '原趋势校准数据已清除，自动目标暂停。请重新校准或在“趋势校准”中恢复活动系数估算。',
                      color: P.red,
                    ),
                  if (t.isNotEmpty) ...[
                    note(
                      '创建 ${_fmtTimestamp(t['created_at'])} · 资料版本 ${t['profile_version'] ?? '未记录'}',
                    ),
                    note(
                      inputs['bmr_method'] == 'manual'
                          ? '输入快照：手工 BMR ${inputs['manual_bmr_kcal']} kcal'
                          : '输入快照：年龄 ${inputs['age'] ?? '未记录'} · 身高 ${inputs['height_cm'] ?? '未记录'} cm · 体重 ${inputs['weight_kg'] ?? '未记录'} kg · 公式性别 ${inputs['formula_sex'] == 'male'
                                ? '男性'
                                : inputs['formula_sex'] == 'female'
                                ? '女性'
                                : '未记录'}',
                    ),
                    note(
                      '活动系数 ${inputs['activity_factor'] ?? '未记录'}；以上为该目标的历史输入。',
                    ),
                    if (inputs.containsKey('calorie_adjustment_kcal'))
                      note(
                        '目标体重输入 ${inputs['goal_target_weight_kg'] ?? '未设置'} kg · 计划日期 ${inputs['goal_target_date'] ?? '未设置'}\n'
                        '热量调整 ${inputs['calorie_adjustment_kcal']} kcal/日（${inputs['custom_calorie_adjustment'] == true ? '手工' : '阶段默认'}）。',
                      ),
                    if (inputs.containsKey('occupation_activity'))
                      note(
                        '当时活动画像：${occupationActivityNames[inputs['occupation_activity']] ?? '职业活动未填写'} · 平均步数 ${inputs['average_steps_per_day'] ?? '未知'}（自填参考，未另外折算热量）。',
                      ),
                    if (inputs['tdee_method'] == 'trend')
                      note(
                        'TDEE 使用 ${inputs['calibration_period_start']} 至 ${inputs['calibration_period_end']} 的观测校准，未与活动系数相乘。',
                      ),
                  ],
                ],
              ),
            ),
            Panel(
              child: Column(
                children: [
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: const Icon(Icons.tune, color: P.green),
                    title: const Text('代谢与营养目标'),
                    subtitle: const Text('适用范围、手工 BMR、活动系数与目标锁定'),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.push(
                      context,
                      MaterialPageRoute(builder: (_) => const MetabolismPage()),
                    ),
                  ),
                  const Divider(color: P.line),
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: const Icon(
                      Icons.fact_check_outlined,
                      color: P.green,
                    ),
                    title: const Text('字段来源与复核'),
                    subtitle: const Text('查看当前值、历史来源与目标计算依据'),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.push(
                      context,
                      MaterialPageRoute(builder: (_) => const ProvenancePage()),
                    ),
                  ),
                  const Divider(color: P.line),
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: const Icon(Icons.timeline, color: P.green),
                    title: const Text('14–28 天趋势校准'),
                    subtitle: const Text('观测摄入、体重与体脂，预览确认后采用'),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.push(
                      context,
                      MaterialPageRoute(
                        builder: (_) => const CalibrationPage(),
                      ),
                    ),
                  ),
                  const Divider(color: P.line),
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: const Icon(Icons.restaurant_menu, color: P.green),
                    title: const Text('饮食偏好与过敏忌口'),
                    subtitle: Text(
                      '过敏原 ${((data['allergies'] as List?) ?? []).length} 项 · ${scenarioNames[data.obj('dining').s('preferred_scenario')] ?? '自己下厨'}',
                    ),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.push(
                      context,
                      MaterialPageRoute(
                        builder: (_) => const DietPreferencesPage(),
                      ),
                    ),
                  ),
                  const Divider(color: P.line),
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: const Icon(Icons.fitness_center, color: P.red),
                    title: const Text('训练偏好与动作限制'),
                    subtitle: Text(
                      '${training['days_per_week'] ?? '--'} 天 / 周 · ${training['session_minutes'] ?? '--'} 分钟 / 次',
                    ),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => runTask(
                      context,
                      () => trainingSheet(context, training),
                    ),
                  ),
                ],
              ),
            ),
            const AccountPanel(),
            Panel(
              child: Column(
                children: [
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: const Icon(Icons.psychology_outlined, color: P.green),
                    title: const Text('Agent 长期记忆与评测指标'),
                    subtitle: const Text('查看三层记忆档案与智能体评测指标'),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.push(
                      context,
                      MaterialPageRoute(builder: (_) => const AgentMemoryPage()),
                    ),
                  ),
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: const Icon(Icons.watch_outlined, color: P.cyan),
                    title: const Text('运动设备与同步'),
                    subtitle: Text(app.device.platformLabel),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.push(
                      context,
                      MaterialPageRoute(builder: (_) => const DevicesPage()),
                    ),
                  ),
                  ListTile(
                    contentPadding: EdgeInsets.zero,
                    leading: const Icon(Icons.lock_outline, color: P.blue),
                    title: const Text('个人数据与隐私'),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.push(
                      context,
                      MaterialPageRoute(builder: (_) => const PrivacyPage()),
                    ),
                  ),
                ],
              ),
            ),
          ],
        );
      },
    );
  }
}

String _fmtTimestamp(dynamic raw) {
  if (raw == null) return '未记录';
  final text = raw.toString().trim();
  if (text.isEmpty) return '未记录';
  final parsed = DateTime.tryParse(text);
  if (parsed == null) return text;
  final local = parsed.toLocal();
  String two(int n) => n.toString().padLeft(2, '0');
  return '${local.year}-${two(local.month)}-${two(local.day)} ${two(local.hour)}:${two(local.minute)}';
}

void validateActivityContext(Json profile) {
  final occupation = profile['occupation_activity'],
      steps = profile['average_steps_per_day'];
  if (![
        'occupation_activity',
        'average_steps_per_day',
      ].every(profile.containsKey) ||
      occupation != null && !occupationActivityNames.containsKey(occupation) ||
      steps != null &&
          (steps is! num ||
              !steps.isFinite ||
              steps != steps.roundToDouble() ||
              steps < 0 ||
              steps > 1000000)) {
    throw ApiException('活动画像响应无效，请检查云端服务版本或数据', code: 'INVALID_RESPONSE');
  }
}

Json validateHeightReview(Json data) {
  final rule = data['height_review_rule'],
      height = data.obj('profile')['height_cm'];
  if (rule is! Map<String, dynamic> ||
      rule['rule_version'] is! String ||
      rule['notice'] is! String ||
      rule['difference_cm'] is! num ||
      !(rule['difference_cm'] as num).isFinite ||
      rule['difference_cm'] <= 0 ||
      rule['difference_cm'] > 130 ||
      height != null &&
          (height is! num ||
              !height.isFinite ||
              height < 100 ||
              height > 230)) {
    throw ApiException('身高复核规则或原值无效，请检查云端服务版本及资料', code: 'INVALID_RESPONSE');
  }
  return rule;
}

Future<void> editProfile(BuildContext context, Json data) async {
  final app = AppScope.of(context), p = data.obj('profile');
  validateActivityContext(p);
  var current = data;
  var heightRule = validateHeightReview(data);
  var heightReviewed = false;
  await editSheet(
    context,
    '身体基础信息',
    [
      Field('display_name', '昵称', value: p['display_name'], required: true),
      Field(
        'birth_date',
        '出生日期 YYYY-MM-DD',
        value: p['birth_date'],
        isDate: true,
        firstDate: DateTime(1920),
        lastDate: userToday(),
      ),
      Field(
        'formula_sex',
        '代谢公式使用的性别',
        value: p['formula_sex'] ?? 'unset',
        choices: const {'unset': '暂不选择', 'male': '男性公式', 'female': '女性公式'},
      ),
      Field(
        'height_cm',
        '身高 cm',
        value: p['height_cm'],
        numeric: true,
        min: 100,
        max: 230,
      ),
      Field(
        'activity_level',
        '日常活动等级',
        value: p['activity_level'],
        choices: activityNames,
      ),
      Field(
        'occupation_activity',
        '职业活动（可不填）',
        value: p['occupation_activity'] ?? 'unset',
        choices: const {'unset': '未填写或不确定', ...occupationActivityNames},
      ),
      Field(
        'average_steps_per_day',
        '日常平均步数（自填，步/日）',
        value: p['average_steps_per_day'],
        numeric: true,
        integer: true,
        min: 0,
        max: 1000000,
      ),
    ],
    (body) async {
      if (body['birth_date'] != null &&
          (DateTime.tryParse(body['birth_date']) == null ||
              dayString(DateTime.parse(body['birth_date'])) !=
                  body['birth_date'])) {
        throw ApiException('出生日期请按 YYYY-MM-DD 填写');
      }
      await app.api.put('/profile', {
        ...body,
        'formula_sex': body['formula_sex'] == 'unset'
            ? null
            : body['formula_sex'],
        'occupation_activity': body['occupation_activity'] == 'unset'
            ? null
            : body['occupation_activity'],
        'version': current.obj('profile')['version'],
        'height_reviewed': heightReviewed,
      });
      app.refresh();
    },
    confirmSave: (body) async {
      heightReviewed = false;
      final previous = current.obj('profile')['height_cm'],
          proposed = body['height_cm'];
      if (previous == null ||
          proposed == null ||
          (proposed - previous).abs() < heightRule['difference_cm']) {
        return true;
      }
      heightReviewed = await confirm(
        context,
        '请核对身高改动',
        '当前档案：$previous cm\n本次填写：$proposed cm\n${heightRule['notice']}\n规则 ${heightRule['rule_version']}',
        label: '已核对，保存原值',
      );
      return heightReviewed;
    },
    introduction: note(
      '身高较大改动会先展示新旧值并请求录入核对；取消保留表单。\n'
      '职业活动与平均步数用于描述日常情况，不是今日设备实测；留空表示未知，0 表示自填为零。\n'
      '日常等级的标准系数为：久坐 1.2、轻度 1.375、中等 1.55、高 1.725、极高 1.9。自定义系数优先；使用观测校准时不按等级重算该观测值。\n'
      '活动系数已包含普通活动；预算按 max(TDEE, BMR + 去重活动消耗) 估算总消耗，只增加超出基准的部分。职业和平均步数不会再增加一份热量。',
    ),
    reload: () async {
      final latest = await app.api.get('/profile');
      validateActivityContext(latest.obj('profile'));
      final latestHeightRule = validateHeightReview(latest);
      current = latest;
      heightRule = latestHeightRule;
      heightReviewed = false;
      app.refresh();
      return {
        ...latest.obj('profile'),
        'formula_sex': latest.obj('profile')['formula_sex'] ?? 'unset',
        'occupation_activity':
            latest.obj('profile')['occupation_activity'] ?? 'unset',
      };
    },
  );
}

Future<void> trainingSheet(BuildContext context, Json data) async {
  final app = AppScope.of(context);
  final catalog = await app.api.get('/training-profile/catalog');
  if (catalog['goals'] is! Map<String, dynamic> ||
      (catalog['goals'] as Map).values.any((value) => value is! String) ||
      ['equipment', 'exercises'].any(
        (key) =>
            catalog[key] is! List ||
            !(catalog[key] as List).every((value) => value is String),
      )) {
    throw ApiException('训练目录响应无效', code: 'INVALID_RESPONSE');
  }
  void validateTraining(Json value) {
    if (value['version'] is! String ||
        !levelNames.containsKey(value['level']) ||
        value['goal_type'] != null &&
            !catalog.obj('goals').containsKey(value['goal_type']) ||
        value['equipment_confirmed'] is! bool ||
        value['pain_notes'] != null && value['pain_notes'] is! String ||
        [
          'equipment',
          'limitations',
          'liked_exercises',
          'avoided_exercises',
        ].any(
          (key) =>
              value[key] is! List ||
              !(value[key] as List).every((item) => item is String),
        ) ||
        [
          'days_per_week',
          'session_minutes',
          'active_kcal_goal',
        ].any((key) => value[key] is! int)) {
      throw ApiException('训练偏好响应无效', code: 'INVALID_RESPONSE');
    }
  }

  validateTraining(data);
  if (!context.mounted) return;
  var current = data;
  await editSheet(
    context,
    '训练偏好与限制',
    [
      Field(
        'goal_type',
        '独立训练目标',
        value: data['goal_type'] ?? 'unset',
        choices: {
          'unset': '未设置',
          ...catalog
              .obj('goals')
              .map((key, value) => MapEntry(key, value as String)),
        },
      ),
      Field('level', '训练水平', value: data['level'], choices: levelNames),
      Field(
        'days_per_week',
        '每周天数',
        value: data['days_per_week'],
        numeric: true,
        integer: true,
        required: true,
        min: 1,
        max: 7,
      ),
      Field(
        'session_minutes',
        '每次分钟数',
        value: data['session_minutes'],
        numeric: true,
        integer: true,
        required: true,
        min: 10,
        max: 240,
      ),
      Field(
        'active_kcal_goal',
        '每日活动目标 kcal',
        value: data['active_kcal_goal'],
        numeric: true,
        integer: true,
        required: true,
        min: 50,
        max: 2000,
      ),
      Field(
        'equipment',
        '可用器械，逗号分隔',
        value: ((data['equipment'] as List?) ?? []).join('，'),
      ),
      Field(
        'equipment_confirmed',
        '器械可用性',
        value: data['equipment_confirmed'] == true ? 'yes' : 'no',
        choices: const {'no': '尚未确认', 'yes': '已确认所列器械'},
      ),
      Field(
        'limitations',
        '动作限制，逗号分隔',
        value: ((data['limitations'] as List?) ?? []).join('，'),
      ),
      Field(
        'pain_notes',
        '伤痛提示（仅提醒，可留空）',
        value: data['pain_notes'],
        multiline: true,
      ),
      Field(
        'liked_exercises',
        '喜欢的动作（准确名称，逗号分隔）',
        value: (data['liked_exercises'] as List).join('，'),
        multiline: true,
      ),
      Field(
        'avoided_exercises',
        '排斥的动作（准确名称，逗号分隔）',
        value: (data['avoided_exercises'] as List).join('，'),
        multiline: true,
      ),
    ],
    (body) async {
      body['equipment'] = words(body['equipment'] ?? '');
      body['limitations'] = words(body['limitations'] ?? '');
      body['liked_exercises'] = words(body['liked_exercises'] ?? '');
      body['avoided_exercises'] = words(body['avoided_exercises'] ?? '');
      body['goal_type'] = body['goal_type'] == 'unset'
          ? null
          : body['goal_type'];
      body['equipment_confirmed'] = body['equipment_confirmed'] == 'yes';
      await app.api.put('/training-profile', {
        ...body,
        'version': current['version'],
      });
      app.refresh();
    },
    reload: () async {
      final latest = (await app.api.get('/profile')).obj('training');
      validateTraining(latest);
      current = latest;
      app.refresh();
      return {
        ...latest,
        'goal_type': latest['goal_type'] ?? 'unset',
        'equipment_confirmed': latest['equipment_confirmed'] == true
            ? 'yes'
            : 'no',
        'equipment': (latest['equipment'] as List).join('，'),
        'limitations': (latest['limitations'] as List).join('，'),
        'liked_exercises': (latest['liked_exercises'] as List).join('，'),
        'avoided_exercises': (latest['avoided_exercises'] as List).join('，'),
      };
    },
    introduction: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        note('训练目标独立于饮食阶段。伤痛与限制只作提醒，不会被解释成诊断或生成医疗康复处方。'),
        note('确认器械后，空列表才表示无器械。个人筛选按器械、目标、天数、时长及明确排斥动作匹配；全部计划仍可手工查看。'),
        ExpansionTile(
          title: const Text('支持的器械与动作名称'),
          children: [
            SelectableText('器械：${(catalog['equipment'] as List).join('、')}'),
            SelectableText('动作：${(catalog['exercises'] as List).join('、')}'),
          ],
        ),
      ],
    ),
  );
}

class DevicesPage extends StatelessWidget {
  const DevicesPage({super.key});
  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return Scaffold(
      appBar: AppBar(title: const Text('运动设备')),
      body: RemoteData<Json>(
        revision: app.revision,
        load: () => app.api.get('/devices'),
        builder: (data) => PageBody(
          children: [
            banner(
              '连接 Health Connect',
              '读取活动热量、步数、心率、体重和体脂',
              Icons.watch,
              () => runTask(context, app.syncHealth),
              color: P.cyan,
            ),
            note(
              '身体数据按类型分批读取历史，再接续变更。完整历史需额外授权；未获历史授权时仅读取近 30 天。活动热量/步数仍按近 7 天读取，心率取近 2 小时。',
            ),
            FutureBuilder<String?>(
              future: app.device.read('pending_body_sync'),
              builder: (context, pending) =>
                  pending.hasError || pending.data != null
                  ? Panel(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          note(
                            pending.hasError
                                ? '本机身体同步页无法读取，请核对云端进度后清除。'
                                : '存在未确认的身体同步页；继续同步会沿用原内容和请求键。',
                          ),
                          TextButton(
                            onPressed: () => runTask(context, () async {
                              if (app.syncing) throw ApiException('请先停止当前同步');
                              if (await confirm(
                                context,
                                '清除本机待处理同步页？',
                                '该页可能已在云端保存。清除仅影响本机；之后从云端保存的进度重新读取，不删除健康历史。',
                              )) {
                                await app.device.write(
                                  'pending_body_sync',
                                  null,
                                );
                                app.refresh();
                              }
                            }),
                            child: const Text('清除本机待处理页'),
                          ),
                        ],
                      ),
                    )
                  : const SizedBox.shrink(),
            ),
            for (final d in data.rows('items'))
              Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    section(d.s('provider')),
                    note('${d['status']} · ${d['sample_count']} 条样本'),
                    note('最近同步 ${d['last_synced_at'] ?? '尚未同步'}'),
                    for (final state in d.rows('body_sync'))
                      note(
                        '${state['record_type'] == 'body_weight' ? '体重' : '体脂'}：${state['authorized'] != true
                            ? '读取授权未确认，保留历史'
                            : state['status'] == 'SUCCEEDED'
                            ? '上次同步完成'
                            : state['status'] == 'PARTIAL'
                            ? '已保存 ${state['pages']} 页，尚未完成'
                            : '等待读取历史'}',
                      ),
                    if (d['provider'] == 'health_connect' &&
                        d['status'] == 'ACTIVE')
                      TextButton(
                        onPressed: () => runTask(context, () async {
                          if (await confirm(
                            context,
                            '重新读取身体历史？',
                            '将重置体重和体脂的同步进度，清除本机待处理页，再核对已授权范围。未见记录保留为历史、暂不参与当前计算；平台明确删除的来源会清除关联数据。范围外历史保留。',
                          )) {
                            await app.restartBodySync(d.s('id'));
                          }
                        }),
                        child: const Text('重新读取身体历史'),
                      ),
                    TextButton(
                      onPressed: () => Navigator.push(
                        context,
                        MaterialPageRoute(
                          builder: (_) =>
                              DeviceBodyHistoryPage(connectionId: d.s('id')),
                        ),
                      ),
                      child: const Text('查看身体样本来源与历史'),
                    ),
                    Wrap(
                      spacing: 8,
                      children: [
                        pill(
                          '停止同步，保留历史',
                          onTap: () => runTask(
                            context,
                            () => disconnect(context, d, false),
                          ),
                        ),
                        pill(
                          '删除设备历史',
                          color: P.red,
                          onTap: () => runTask(
                            context,
                            () => disconnect(context, d, true),
                          ),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
          ],
        ),
      ),
    );
  }
}

Future<void> disconnect(BuildContext context, Json device, bool delete) async {
  final app = AppScope.of(context);
  if (!await confirm(
    context,
    delete ? '永久删除设备历史？' : '停止设备同步？',
    delete
        ? '将删除该连接的样本、关联测量、引用它们的校准快照和目标，并重新计算统计，无法撤销。被清除校准的目标需重新选择来源。'
        : '保留原始历史记录，停止后续导入。',
  )) {
    return;
  }
  app.cancelHealthSync();
  await app.device.write('health_auto_sync', null);
  await app.device.write('pending_body_sync', null);
  if (device['provider'] == 'health_connect') await app.device.revokeHealth();
  await app.api.delete('/devices/${device['id']}?delete_history=$delete');
  app.refresh();
}
