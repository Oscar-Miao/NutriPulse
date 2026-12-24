import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'core/api.dart';
import 'core/app_scope.dart';
import 'core/native_device.dart';
import 'features/diet/diet_page.dart';
import 'features/fitness/fitness_page.dart';
import 'features/eat/eat_page.dart';
import 'features/analytics/analytics_page.dart';
import 'features/auth/auth_page.dart';
import 'features/profile/profile_page.dart';
import 'ui/design.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(NutriPulseStart(device: NativeDevice()));
}

class NutriPulseStart extends StatefulWidget {
  final NativeDevice device;
  const NutriPulseStart({super.key, required this.device});
  @override
  State<NutriPulseStart> createState() => _NutriPulseStartState();
}

class _NutriPulseStartState extends State<NutriPulseStart> {
  AppController? controller;
  String? unauthenticatedUrl;
  Object? error;
  bool loading = true;

  @override
  void initState() {
    super.initState();
    load();
  }

  Future<void> load() async {
    setState(() {
      loading = true;
      error = null;
      unauthenticatedUrl = null;
    });
    try {
      final settings = await widget.device.settings();
      if (!mounted) return;
      final url = settings['url'] as String;
      final token = settings['token'] as String;
      if (token.trim().isEmpty) {
        setState(() {
          controller?.api.close(force: true);
          controller?.dispose();
          controller = null;
          unauthenticatedUrl = url;
        });
        return;
      }
      setState(() {
        controller?.api.close(force: true);
        controller?.dispose();
        controller = AppController(
          ApiClient(baseUrl: url, token: token),
          widget.device,
          onSignedOut: load,
        );
      });
    } catch (failure) {
      // The application startup is the outer boundary for local platform failures.
      if (mounted) setState(() => error = failure);
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  @override
  void dispose() {
    controller?.api.close(force: true);
    controller?.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (controller != null) return NutriPulse(controller: controller!);
    if (unauthenticatedUrl != null) {
      return MaterialApp(
        title: 'NutriPulse',
        debugShowCheckedModeBanner: false,
        theme: appTheme(),
        locale: const Locale('zh', 'CN'),
        supportedLocales: const [Locale('zh', 'CN'), Locale('en')],
        localizationsDelegates: GlobalMaterialLocalizations.delegates,
        home: AuthPage(
          device: widget.device,
          initialUrl: unauthenticatedUrl!,
          onAuthenticated: load,
        ),
      );
    }
    final credentialFailure =
        error is PlatformException &&
        (error as PlatformException).code == 'CREDENTIALS_UNREADABLE';
    return MaterialApp(
      title: 'NutriPulse',
      debugShowCheckedModeBanner: false,
      theme: appTheme(),
      home: Builder(
        builder: (context) => Scaffold(
          appBar: AppBar(title: const Text('NutriPulse')),
          body: loading
              ? const Center(child: CircularProgressIndicator())
              : PageBody(
                  children: [
                    section('本机设置读取失败'),
                    note('$error', color: P.red),
                    action('重新读取本机设置', load),
                    if (credentialFailure)
                      action(
                        '清除损坏的访问凭据',
                        () => runTask(context, () async {
                          if (!await confirm(
                            context,
                            '清除本机访问凭据？',
                            '清除后需重新配对电脑服务。账本、健康记录与本机照片草稿保留。',
                          )) {
                            return;
                          }
                          await widget.device.clearCredentials();
                          if (mounted) await load();
                        }),
                      ),
                  ],
                ),
        ),
      ),
    );
  }
}

class NutriPulse extends StatelessWidget {
  final AppController controller;
  const NutriPulse({super.key, required this.controller});
  @override
  Widget build(BuildContext context) => AppScope(
    controller: controller,
    child: MaterialApp(
      title: 'NutriPulse',
      debugShowCheckedModeBanner: false,
      theme: appTheme(),
      locale: const Locale('zh', 'CN'),
      supportedLocales: const [Locale('zh', 'CN'), Locale('en')],
      localizationsDelegates: GlobalMaterialLocalizations.delegates,
      home: const HomeShell(),
    ),
  );
}

class HomeShell extends StatelessWidget {
  const HomeShell({super.key});
  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    const labels = ['饮食', '健身', '吃什么', '数据', '我的'];
    const icons = [
      Icons.restaurant_rounded,
      Icons.fitness_center_rounded,
      Icons.auto_awesome,
      Icons.bar_chart_rounded,
      Icons.person_outline_rounded,
    ];
    return Scaffold(
      appBar: AppBar(
        toolbarHeight: 54,
        titleSpacing: 20,
        title: const Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(Icons.favorite_rounded, color: P.green, size: 24),
            SizedBox(width: 7),
            Flexible(
              child: FittedBox(
                fit: BoxFit.scaleDown,
                child: Text(
                  'NutriPulse',
                  style: TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
                ),
              ),
            ),
          ],
        ),
        actions: [
          IconButton(
            tooltip: '电脑连接设置',
            onPressed: () => connectionSheet(context),
            icon: const Icon(Icons.wifi_rounded, color: P.muted),
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: IndexedStack(
        index: app.tab,
        children: const [
          DietPage(),
          FitnessPage(),
          EatPage(),
          AnalyticsPage(),
          ProfilePage(),
        ],
      ),
      bottomNavigationBar: Container(
        decoration: const BoxDecoration(
          color: Colors.white,
          border: Border(top: BorderSide(color: P.line)),
        ),
        child: SafeArea(
          top: false,
          child: SizedBox(
            height: 76,
            child: Row(
              children: List.generate(5, (i) {
                final selected = app.tab == i;
                return Expanded(
                  child: Semantics(
                    selected: selected,
                    button: true,
                    label: labels[i],
                    child: InkWell(
                      key: ValueKey('nav-$i'),
                      onTap: () => app.navigate(i),
                      child: Column(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          Container(
                            width: i == 2 ? 42 : 38,
                            height: i == 2 ? 42 : 32,
                            decoration: BoxDecoration(
                              color: i == 2
                                  ? P.green
                                  : selected
                                  ? P.softGreen
                                  : Colors.transparent,
                              borderRadius: BorderRadius.circular(
                                i == 2 ? 15 : 11,
                              ),
                            ),
                            child: Icon(
                              icons[i],
                              size: i == 2 ? 24 : 23,
                              color: i == 2
                                  ? Colors.white
                                  : selected
                                  ? (i == 1 ? P.red : P.deepGreen)
                                  : P.muted,
                            ),
                          ),
                          const SizedBox(height: 4),
                          Text(
                            labels[i],
                            maxLines: 1,
                            style: TextStyle(
                              fontSize: 10,
                              color: selected ? P.deepGreen : P.muted,
                              fontWeight: selected
                                  ? FontWeight.w700
                                  : FontWeight.w400,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                );
              }),
            ),
          ),
        ),
      ),
    );
  }
}
