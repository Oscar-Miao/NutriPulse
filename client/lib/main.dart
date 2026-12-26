import 'dart:ui';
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
  bool _handlingUnauthorized = false;

  @override
  void initState() {
    super.initState();
    load();
  }

  Future<void> _handleUnauthorized() async {
    if (_handlingUnauthorized || !mounted) return;
    _handlingUnauthorized = true;
    try {
      await widget.device.clearCredentials();
      if (mounted) await load();
    } finally {
      _handlingUnauthorized = false;
    }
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
          ApiClient(
            baseUrl: url,
            token: token,
            onUnauthorized: _handleUnauthorized,
          ),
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
                            '清除后需重新登录云端账号。账本、健康记录与本机照片草稿保留。',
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
    const labels = ['摘要', '训练', '吃什么', '数据', '浏览'];
    const icons = [
      Icons.favorite_rounded,
      Icons.local_fire_department_rounded,
      Icons.auto_awesome_rounded,
      Icons.bar_chart_rounded,
      Icons.grid_view_rounded,
    ];
    return Scaffold(
      extendBody: true,
      body: SafeArea(
        bottom: false,
        child: IndexedStack(
          index: app.tab,
          children: const [
            DietPage(),
            FitnessPage(),
            EatPage(),
            AnalyticsPage(),
            ProfilePage(),
          ],
        ),
      ),
      bottomNavigationBar: SafeArea(
        top: false,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(14, 0, 14, 10),
          child: ClipRRect(
            borderRadius: BorderRadius.circular(32),
            child: BackdropFilter(
              filter: ImageFilter.blur(sigmaX: 24, sigmaY: 24),
              child: Container(
                height: 62,
                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 5),
                decoration: BoxDecoration(
                  color: Colors.white.withValues(alpha: 0.78),
                  borderRadius: BorderRadius.circular(32),
                  border: Border.all(
                    color: Colors.white.withValues(alpha: 0.92),
                    width: 0.8,
                  ),
                  boxShadow: const [
                    BoxShadow(
                      color: Color(0x16000000),
                      blurRadius: 24,
                      offset: Offset(0, 8),
                    ),
                  ],
                ),
                child: Row(
                  children: List.generate(5, (i) {
                    final selected = app.tab == i;
                    final color = selected ? P.blue : P.secondary;
                    return Expanded(
                      child: Semantics(
                        selected: selected,
                        button: true,
                        label: labels[i],
                        child: InkWell(
                          key: ValueKey('nav-$i'),
                          borderRadius: BorderRadius.circular(26),
                          onTap: () => app.navigate(i),
                          child: AnimatedContainer(
                            duration: const Duration(milliseconds: 180),
                            curve: Curves.easeOutCubic,
                            decoration: BoxDecoration(
                              color: selected ? P.softBlue : Colors.transparent,
                              borderRadius: BorderRadius.circular(26),
                            ),
                            child: Column(
                              mainAxisAlignment: MainAxisAlignment.center,
                              children: [
                                Icon(icons[i], size: 21, color: color),
                                const SizedBox(height: 2),
                                Text(
                                  labels[i],
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: TextStyle(
                                    fontSize: 10,
                                    color: color,
                                    fontWeight: selected
                                        ? FontWeight.w700
                                        : FontWeight.w500,
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ),
                    );
                  }),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
