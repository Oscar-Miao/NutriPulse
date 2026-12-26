import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';
import 'weighted_preferences_editor.dart';

class DietPreferencesPage extends StatefulWidget {
  const DietPreferencesPage({super.key});
  @override
  State<DietPreferencesPage> createState() => _DietPreferencesPageState();
}

class _DietPreferencesPageState extends State<DietPreferencesPage> {
  final form = GlobalKey<FormState>();
  final restrictions = TextEditingController(),
      cost = TextEditingController(),
      minutes = TextEditingController();
  Json? catalog;
  String? version, scenario, error;
  List<Json> preferences = [];
  List<String> preferenceIds = [];
  Map<String, dynamic> flavorWeights = {};
  int flavorEpoch = 0;
  Map<String, String> allergies = {};
  bool started = false,
      busy = false,
      submitting = false,
      confirming = false,
      conflict = false;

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
    for (final control in [restrictions, cost, minutes]) {
      control.dispose();
    }
    super.dispose();
  }

  Future<void> load() async {
    final app = AppScope.of(context);
    if (version != null &&
        !await confirm(context, '重新读取最新饮食限制？', '当前未保存的输入将被替换。')) {
      return;
    }
    if (!mounted) return;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final responses = await Future.wait([
        app.api.get('/preferences/catalog'),
        app.api.get('/profile'),
      ]);
      final options = responses[0], state = responses[1];
      if (['allergens', 'severities', 'restrictions', 'foods'].any(
        (key) =>
            options[key] is! Map<String, dynamic> ||
            (options[key] as Map).isEmpty ||
            (options[key] as Map).entries.any(
              (entry) => entry.key is! String || entry.value is! String,
            ),
      )) {
        throw ApiException('饮食限制目录无效', code: 'INVALID_RESPONSE');
      }
      if (options['flavors'] is! List ||
          !(options['flavors'] as List).every((value) => value is String) ||
          options['preference_categories'] is! Map<String, dynamic> ||
          (options['preference_categories'] as Map).values.any(
            (definition) =>
                definition is! Map<String, dynamic> ||
                definition['label'] is! String ||
                definition['values'] is! Map<String, dynamic> ||
                (definition['values'] as Map).values.any(
                  (value) => value is! String,
                ),
          )) {
        throw ApiException('加权偏好目录无效', code: 'INVALID_RESPONSE');
      }
      final grades = state['allergy_severities'], dining = state['dining'];
      if (state['preferences_version'] is! String ||
          state['allergies'] is! List ||
          !(state['allergies'] as List).every(
            (value) =>
                value is String && options.obj('allergens').containsKey(value),
          ) ||
          grades is! Map<String, dynamic> ||
          grades.length != (state['allergies'] as List).length ||
          grades.entries.any(
            (entry) =>
                !(state['allergies'] as List).contains(entry.key) ||
                entry.value is! String ||
                !options.obj('severities').containsKey(entry.value),
          ) ||
          state['restrictions'] is! List ||
          !(state['restrictions'] as List).every((value) => value is String) ||
          state['preferences'] is! List ||
          !(state['preferences'] as List).every(
            (row) => row is Map<String, dynamic>,
          ) ||
          dining is! Map<String, dynamic> ||
          !scenarioNames.containsKey(dining['preferred_scenario']) ||
          dining['flavors'] is! List ||
          !(dining['flavors'] as List).every((value) => value is String) ||
          dining['flavor_weights'] is! Map<String, dynamic> ||
          (dining['flavor_weights'] as Map).length !=
              (dining['flavors'] as List).length ||
          (dining['flavor_weights'] as Map).entries.any(
            (entry) =>
                !(dining['flavors'] as List).contains(entry.key) ||
                !(options['flavors'] as List).contains(entry.key) ||
                entry.value is! num ||
                !(entry.value as num).isFinite ||
                entry.value < -1 ||
                entry.value > 1,
          ) ||
          ['max_cost_cny', 'max_cook_minutes'].any(
            (key) =>
                dining[key] != null &&
                (dining[key] is! num || !(dining[key] as num).isFinite),
          )) {
        throw ApiException('饮食限制或分级响应无效', code: 'INVALID_RESPONSE');
      }
      if (!mounted) return;
      setState(() {
        catalog = options;
        version = state['preferences_version'] as String;
        allergies = grades.map((key, value) => MapEntry(key, value as String));
        preferences = state.rows('preferences');
        preferenceIds = [for (final _ in preferences) operationKey()];
        flavorWeights = object(dining['flavor_weights']);
        flavorEpoch++;
        scenario = dining['preferred_scenario'] as String;
        restrictions.text = (state['restrictions'] as List).join('，');
        cost.text = dining['max_cost_cny']?.toString() ?? '';
        minutes.text = dining['max_cook_minutes']?.toString() ?? '';
        conflict = false;
      });
      app.refresh();
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> save() async {
    if (!form.currentState!.validate()) return;
    final app = AppScope.of(context);
    final names = allergies.keys.toList()..sort();
    final body = <String, dynamic>{
      'version': version,
      'allergies': names,
      'allergy_severities': {for (final name in names) name: allergies[name]},
      'restrictions': words(restrictions.text),
      'preferences': [
        for (final row in preferences)
          {...row, 'weight': double.parse(row['weight'].toString().trim())},
      ],
      'dining': {
        'flavors': flavorWeights.keys.toList(),
        'flavor_weights': {
          for (final entry in flavorWeights.entries)
            entry.key: double.parse(entry.value.toString().trim()),
        },
        'preferred_scenario': scenario,
        'max_cost_cny': cost.text.trim().isEmpty
            ? null
            : double.parse(cost.text.trim()),
        'max_cook_minutes': minutes.text.trim().isEmpty
            ? null
            : double.parse(minutes.text.trim()).toInt(),
      },
    };
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final proposal = await app.api.post('/preferences/preview', body);
      final values = proposal['values'];
      if (proposal['input_fingerprint'] is! String ||
          !RegExp(r'^[0-9a-f]{64}$').hasMatch(proposal['input_fingerprint']) ||
          proposal['mappings'] is! List ||
          !(proposal['mappings'] as List).every(
            (row) =>
                row is Map<String, dynamic> &&
                [
                  'raw',
                  'code',
                  'label',
                  'kind',
                ].every((key) => row[key] is String),
          ) ||
          proposal['warnings'] is! List ||
          !(proposal['warnings'] as List).every((value) => value is String) ||
          values is! Map<String, dynamic> ||
          values['version'] != version ||
          values['allergies'] is! List ||
          !(values['allergies'] as List).every(
            (value) =>
                value is String && catalog!.obj('allergens').containsKey(value),
          ) ||
          values['allergy_severities'] is! Map<String, dynamic> ||
          (values['allergy_severities'] as Map).length !=
              (values['allergies'] as List).length ||
          (values['allergy_severities'] as Map).entries.any(
            (entry) =>
                !(values['allergies'] as List).contains(entry.key) ||
                !catalog!.obj('severities').containsKey(entry.value),
          )) {
        throw ApiException('限制映射预览无效，未保存', code: 'INVALID_RESPONSE');
      }
      if (values['preferences'] is! List ||
          (values['preferences'] as List).any(
            (row) =>
                row is! Map<String, dynamic> ||
                !catalog!
                    .obj('preference_categories')
                    .containsKey(row['category']) ||
                !object(
                  catalog!.obj('preference_categories')[row['category']],
                ).obj('values').containsKey(row['value_code']) ||
                row['weight'] is! num ||
                !(row['weight'] as num).isFinite,
          ) ||
          values['dining'] is! Map<String, dynamic> ||
          (values['dining'] as Map)['flavor_weights']
              is! Map<String, dynamic> ||
          object(values['dining'])
              .obj('flavor_weights')
              .entries
              .any(
                (entry) =>
                    !(catalog!['flavors'] as List).contains(entry.key) ||
                    entry.value is! num ||
                    !(entry.value as num).isFinite,
              )) {
        throw ApiException('加权偏好预览无效，未保存', code: 'INVALID_RESPONSE');
      }
      if (!mounted) return;
      setState(() => confirming = true);
      final lines = <String>[
        '请核对标准标签和自报分级。确认后立即用于推荐与方案入账校验。',
        if ((values['allergies'] as List).isEmpty) '未登记过敏原。',
        for (final code in values['allergies'] as List)
          '${catalog!.obj('allergens')[code]}：${catalog!.obj('severities')[(values['allergy_severities'] as Map)[code]]}',
        for (final row in proposal.rows('mappings'))
          '${row['kind'] == 'allergy' ? '过敏原' : '忌口'}：${row['raw']} → ${row['label']}',
        for (final row in object(values).rows('preferences'))
          '${object(catalog!.obj('preference_categories')[row['category']])['label']}：'
              '${object(catalog!.obj('preference_categories')[row['category']]).obj('values')[row['value_code']]} · 权重 ${row['weight']}',
        for (final entry in object(
          values['dining'],
        ).obj('flavor_weights').entries)
          '口味：${entry.key} · 权重 ${entry.value}',
        ...(proposal['warnings'] as List).cast<String>(),
      ];
      final approved = await confirm(
        context,
        '确认饮食限制与映射',
        lines.join('\n'),
        label: '确认保存',
      );
      if (!approved || !mounted) return;
      setState(() {
        confirming = false;
        submitting = true;
      });
      await app.api.put('/preferences', {
        ...body,
        'preview_fingerprint': proposal['input_fingerprint'],
      });
      app.refresh();
      if (mounted) Navigator.pop(context);
    } on Exception catch (failure) {
      if (mounted) {
        setState(() {
          error = failure.toString();
          conflict =
              failure is ApiException && failure.code == 'VERSION_CONFLICT';
        });
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(failure.toString())));
      }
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
  Widget build(BuildContext context) => PopScope(
    canPop: !submitting,
    child: Scaffold(
      appBar: AppBar(title: const Text('饮食偏好与限制')),
      body: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(20, 12, 20, 80),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (busy && !confirming) const LinearProgressIndicator(),
            if (error != null) note(error!, color: P.red),
            TextButton(
              onPressed: busy ? null : load,
              child: const Text('重新读取并替换表单'),
            ),
            if (catalog != null)
              Form(
                key: form,
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Panel(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          section('过敏原与自报严重程度'),
                          note('所有等级均排除对应过敏原。未分级不是轻度；应用不评估医学严重程度或餐厅交叉接触。'),
                          Wrap(
                            spacing: 8,
                            children: [
                              for (final entry
                                  in catalog!.obj('allergens').entries)
                                FilterChip(
                                  label: Text(entry.value as String),
                                  selected: allergies.containsKey(entry.key),
                                  onSelected: busy
                                      ? null
                                      : (selected) => setState(() {
                                          if (selected) {
                                            allergies[entry.key] = 'unknown';
                                          } else {
                                            allergies.remove(entry.key);
                                          }
                                        }),
                                ),
                            ],
                          ),
                          for (final code in allergies.keys)
                            Padding(
                              padding: const EdgeInsets.only(top: 12),
                              child: DropdownButtonFormField<String>(
                                key: ValueKey('$code-${allergies[code]}'),
                                initialValue: allergies[code],
                                isExpanded: true,
                                decoration: InputDecoration(
                                  labelText:
                                      '${catalog!.obj('allergens')[code]} · 自报程度',
                                ),
                                items: [
                                  for (final entry
                                      in catalog!.obj('severities').entries)
                                    DropdownMenuItem(
                                      value: entry.key,
                                      child: Text(entry.value as String),
                                    ),
                                ],
                                onChanged: busy
                                    ? null
                                    : (value) {
                                        if (value != null) {
                                          setState(
                                            () => allergies[code] = value,
                                          );
                                        }
                                      },
                              ),
                            ),
                        ],
                      ),
                    ),
                    Panel(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          section('忌口、饮食模式与宗教/文化限制'),
                          TextFormField(
                            controller: restrictions,
                            enabled: !busy,
                            maxLines: 3,
                            decoration: const InputDecoration(
                              labelText: '忌口或模式，逗号分隔',
                              hintText: '米饭、纯素、不吃牛肉、清真',
                            ),
                          ),
                          note(
                            '自由文本须在预览中映射并确认。无法识别的词不能作为已生效限制保存；认证缺失时不提供声称满足认证的推荐。',
                          ),
                          ExpansionTile(
                            title: const Text('支持的模式与食材'),
                            children: [
                              note('点选可追加明确的标准标签，再在预览中核对。'),
                              Wrap(
                                spacing: 8,
                                children: [
                                  for (final entry in {
                                    ...catalog!.obj('restrictions'),
                                    ...catalog!.obj('foods'),
                                  }.entries)
                                    ActionChip(
                                      label: Text(entry.value as String),
                                      onPressed: busy
                                          ? null
                                          : () => setState(() {
                                              restrictions.text = [
                                                ...words(restrictions.text),
                                                entry.key,
                                              ].join('，');
                                            }),
                                    ),
                                ],
                              ),
                              note('也支持上列过敏原。'),
                            ],
                          ),
                        ],
                      ),
                    ),
                    Panel(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          section('用餐偏好'),
                          note('口味权重：正值更偏好，负值少推荐，0 为中立。'),
                          Wrap(
                            spacing: 8,
                            children: [
                              for (final flavor in catalog!['flavors'] as List)
                                FilterChip(
                                  label: Text(flavor as String),
                                  selected: flavorWeights.containsKey(flavor),
                                  onSelected: busy
                                      ? null
                                      : (selected) => setState(() {
                                          if (selected) {
                                            flavorWeights[flavor] = '';
                                          } else {
                                            flavorWeights.remove(flavor);
                                          }
                                        }),
                                ),
                            ],
                          ),
                          for (final flavor in flavorWeights.keys)
                            Padding(
                              padding: const EdgeInsets.only(top: 10),
                              child: TextFormField(
                                key: ValueKey('flavor-$flavor-$flavorEpoch'),
                                initialValue: flavorWeights[flavor].toString(),
                                enabled: !busy,
                                keyboardType:
                                    const TextInputType.numberWithOptions(
                                      decimal: true,
                                      signed: true,
                                    ),
                                decoration: InputDecoration(
                                  labelText: '$flavor · 口味权重',
                                ),
                                validator: (value) {
                                  final parsed = double.tryParse(value!.trim());
                                  return parsed == null ||
                                          !parsed.isFinite ||
                                          parsed < -1 ||
                                          parsed > 1
                                      ? '请输入 -1 至 1 的有限数值'
                                      : null;
                                },
                                onChanged: (value) =>
                                    flavorWeights[flavor] = value,
                              ),
                            ),
                          const SizedBox(height: 12),
                          DropdownButtonFormField<String>(
                            key: ValueKey('scenario-$scenario'),
                            initialValue: scenario,
                            isExpanded: true,
                            decoration: const InputDecoration(
                              labelText: '默认用餐场景',
                            ),
                            items: [
                              for (final entry in scenarioNames.entries)
                                DropdownMenuItem(
                                  value: entry.key,
                                  child: Text(entry.value),
                                ),
                            ],
                            onChanged: busy
                                ? null
                                : (value) => setState(() => scenario = value),
                          ),
                          const SizedBox(height: 12),
                          TextFormField(
                            controller: cost,
                            enabled: !busy,
                            keyboardType: TextInputType.number,
                            decoration: const InputDecoration(
                              labelText: '单餐预算 ¥（可留空）',
                            ),
                            validator: (value) {
                              if (value!.trim().isEmpty) return null;
                              final parsed = double.tryParse(value.trim());
                              return parsed == null ||
                                      !parsed.isFinite ||
                                      parsed < 1 ||
                                      parsed > 1000
                                  ? '请输入 1–1000 元或留空'
                                  : null;
                            },
                          ),
                          const SizedBox(height: 12),
                          TextFormField(
                            controller: minutes,
                            enabled: !busy,
                            keyboardType: TextInputType.number,
                            decoration: const InputDecoration(
                              labelText: '最长烹饪分钟（可留空）',
                            ),
                            validator: (value) {
                              if (value!.trim().isEmpty) return null;
                              final parsed = double.tryParse(value.trim());
                              return parsed == null ||
                                      !parsed.isFinite ||
                                      parsed != parsed.truncateToDouble() ||
                                      parsed < 5 ||
                                      parsed > 240
                                  ? '请输入 5–240 的整数分钟或留空'
                                  : null;
                            },
                          ),
                        ],
                      ),
                    ),
                    WeightedPreferencesEditor(
                      categories: catalog!.obj('preference_categories'),
                      rows: preferences,
                      identities: preferenceIds,
                      busy: busy,
                      changed: () => setState(() {}),
                    ),
                    action('预览限制并确认', busy || conflict ? null : save),
                  ],
                ),
              ),
          ],
        ),
      ),
    ),
  );
}
