import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/data.dart';
import '../../core/native_device.dart';
import '../../ui/design.dart';

const defaultCloudUrl = 'https://nutripulse.dorachan.top';

/// Multi-user login & registration screen with admin-approval workflow.
class AuthPage extends StatefulWidget {
  final NativeDevice device;
  final String initialUrl;
  final VoidCallback onAuthenticated;
  final ApiClient Function(String baseUrl)? clientFactory;

  const AuthPage({
    super.key,
    required this.device,
    required this.initialUrl,
    required this.onAuthenticated,
    this.clientFactory,
  });

  @override
  State<AuthPage> createState() => _AuthPageState();
}

class _AuthPageState extends State<AuthPage> {
  bool _registerMode = false;
  bool _showServer = false;
  bool _busy = false;
  String? _bannerError;
  String? _bannerSuccess;

  late final TextEditingController _urlCtrl;
  final _userCtrl = TextEditingController();
  final _passCtrl = TextEditingController();
  final _nickCtrl = TextEditingController();
  final _noteCtrl = TextEditingController();

  @override
  void initState() {
    super.initState();
    final initial = widget.initialUrl.trim();
    // Default new/unauthenticated clients to the cloud HTTPS endpoint.
    final resolved =
        (initial.isEmpty || initial == 'http://10.0.2.2:8787')
            ? defaultCloudUrl
            : initial;
    _urlCtrl = TextEditingController(text: resolved);
  }

  @override
  void dispose() {
    _urlCtrl.dispose();
    _userCtrl.dispose();
    _passCtrl.dispose();
    _nickCtrl.dispose();
    _noteCtrl.dispose();
    super.dispose();
  }

  String _normalizedUrl() {
    var u = _urlCtrl.text.trim();
    if (u.isEmpty) u = defaultCloudUrl;
    while (u.endsWith('/')) {
      u = u.substring(0, u.length - 1);
    }
    return u;
  }

  Future<void> _submit() async {
    final username = _userCtrl.text.trim();
    final password = _passCtrl.text;
    if (username.isEmpty || password.isEmpty) {
      setState(() => _bannerError = '请填写用户名和密码');
      return;
    }
    setState(() {
      _busy = true;
      _bannerError = null;
      _bannerSuccess = null;
    });
    final baseUrl = _normalizedUrl();
    final client = widget.clientFactory?.call(baseUrl) ?? ApiClient(baseUrl: baseUrl);
    try {
      if (_registerMode) {
        final res = await client.post('/auth/register', {
          'username': username,
          'password': password,
          'display_name': _nickCtrl.text.trim().isEmpty
              ? username
              : _nickCtrl.text.trim(),
          'note': _noteCtrl.text.trim(),
        });
        if (!mounted) return;
        setState(() {
          _bannerSuccess =
              res.s('message').isNotEmpty
                  ? res.s('message')
                  : '注册申请已提交，请等待管理员审批后登录';
          _registerMode = false;
        });
      } else {
        final res = await client.post('/auth/login', {
          'username': username,
          'password': password,
        });
        final token = res.s('access_token');
        if (token.isEmpty) {
          throw ApiException('服务端未返回有效访问令牌');
        }
        await widget.device.configure(baseUrl, token);
        if (!mounted) return;
        widget.onAuthenticated();
      }
    } on Exception catch (error) {
      if (mounted) setState(() => _bannerError = error.toString());
    } finally {
      client.close();
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      body: SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(22, 36, 22, 32),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const Row(
                children: [
                  Icon(Icons.favorite_rounded, color: P.green, size: 34),
                  SizedBox(width: 10),
                  Text(
                    'NutriPulse',
                    style: TextStyle(fontSize: 28, fontWeight: FontWeight.w800),
                  ),
                ],
              ),
              const SizedBox(height: 6),
              note('反断签弹性健康管理 · 多智能体饮食与训练调度'),
              const SizedBox(height: 22),
              Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    SegmentedButton<bool>(
                      segments: const [
                        ButtonSegment(value: false, label: Text('账号登录')),
                        ButtonSegment(value: true, label: Text('注册申请')),
                      ],
                      selected: {_registerMode},
                      onSelectionChanged: _busy
                          ? null
                          : (s) => setState(() {
                              _registerMode = s.first;
                              _bannerError = null;
                            }),
                    ),
                    const SizedBox(height: 16),
                    TextField(
                      controller: _userCtrl,
                      textInputAction: TextInputAction.next,
                      decoration: const InputDecoration(
                        labelText: '用户名',
                        hintText: '3-32 位字母/数字/下划线',
                      ),
                    ),
                    const SizedBox(height: 12),
                    if (_registerMode) ...[
                      TextField(
                        controller: _nickCtrl,
                        textInputAction: TextInputAction.next,
                        decoration: const InputDecoration(
                          labelText: '显示昵称',
                          hintText: '例如：小王同学',
                        ),
                      ),
                      const SizedBox(height: 12),
                    ],
                    TextField(
                      controller: _passCtrl,
                      obscureText: true,
                      textInputAction: _registerMode
                          ? TextInputAction.next
                          : TextInputAction.done,
                      onSubmitted: (_) => _registerMode ? null : _submit(),
                      decoration: const InputDecoration(
                        labelText: '密码',
                        hintText: '至少 6 位',
                      ),
                    ),
                    if (_registerMode) ...[
                      const SizedBox(height: 12),
                      TextField(
                        controller: _noteCtrl,
                        decoration: const InputDecoration(
                          labelText: '申请备注（选填）',
                          hintText: '例如：软件工程课程组员，便于管理员审批',
                        ),
                      ),
                      const SizedBox(height: 8),
                      note('提交注册后账号为待审批状态，需管理员在控制台批准后方可登录。'),
                    ],
                    if (_bannerError != null) ...[
                      const SizedBox(height: 10),
                      Container(
                        padding: const EdgeInsets.all(10),
                        decoration: BoxDecoration(
                          color: P.red.withValues(alpha: 0.1),
                          borderRadius: BorderRadius.circular(10),
                        ),
                        child: Text(
                          _bannerError!,
                          style: const TextStyle(color: P.red, fontSize: 13),
                        ),
                      ),
                    ],
                    if (_bannerSuccess != null) ...[
                      const SizedBox(height: 10),
                      Container(
                        padding: const EdgeInsets.all(10),
                        decoration: BoxDecoration(
                          color: P.softGreen,
                          borderRadius: BorderRadius.circular(10),
                        ),
                        child: Text(
                          _bannerSuccess!,
                          style: const TextStyle(
                            color: P.deepGreen,
                            fontSize: 13,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ),
                    ],
                    const SizedBox(height: 16),
                    FilledButton(
                      onPressed: _busy ? null : _submit,
                      style: FilledButton.styleFrom(
                        backgroundColor: P.green,
                        padding: const EdgeInsets.symmetric(vertical: 14),
                      ),
                      child: Text(
                        _busy
                            ? '提交中…'
                            : (_registerMode ? '提交注册申请' : '立即登录'),
                      ),
                    ),
                  ],
                ),
              ),
              TextButton.icon(
                onPressed: () => setState(() => _showServer = !_showServer),
                icon: Icon(
                  _showServer ? Icons.expand_less : Icons.dns_outlined,
                  size: 18,
                ),
                label: Text(
                  _showServer ? '收起服务器地址' : '云端服务：${_normalizedUrl()}',
                  overflow: TextOverflow.ellipsis,
                ),
              ),
              if (_showServer)
                Panel(
                  child: TextField(
                    controller: _urlCtrl,
                    decoration: const InputDecoration(
                      labelText: '后端服务地址',
                      hintText: defaultCloudUrl,
                    ),
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }
}
