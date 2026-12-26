import 'package:flutter/material.dart';
import '../core/api.dart';
import '../core/data.dart';

/// Apple Human Interface Guidelines (iOS 26 Health) semantic design tokens.
abstract final class P {
  // Semantic domain tints (zero muddy colors)
  static const green = Color(0xFF28CD41),
      deepGreen = Color(0xFF1F9D35),
      softGreen = Color(0x1A28CD41),
      carb = Color(0xFFFF9500),
      red = Color(0xFFFF5722),
      softRed = Color(0x1AFF5722),
      blue = Color(0xFF007AFF),
      softBlue = Color(0x16007AFF),
      yellow = Color(0xFFFFB300),
      cyan = Color(0xFF00A8E8),
      indigo = Color(0xFF5856D6),
      softIndigo = Color(0x185856D6);

  // iOS System Grouped surfaces & typography labels
  static const background = Color(0xFFF2F2F7),
      surface = Color(0xFFFFFFFF),
      ink = Color(0xFF000000),
      secondary = Color(0xFF6E6E73),
      muted = Color(0xFF8E8E93),
      chevron = Color(0xFFC7C7CC),
      line = Color(0x1F3C3C43),
      track = Color(0x143C3C43);
}

ThemeData appTheme() => ThemeData(
  useMaterial3: true,
  scaffoldBackgroundColor: P.background,
  colorScheme: ColorScheme.fromSeed(
    seedColor: P.blue,
    primary: P.blue,
    secondary: P.green,
    surface: P.surface,
  ),
  dividerColor: P.line,
  dividerTheme: const DividerThemeData(color: P.line, thickness: 0.5, space: 1),
  textTheme: const TextTheme(
    bodyMedium: TextStyle(color: P.ink, fontSize: 15, height: 1.45),
    titleLarge: TextStyle(
      color: P.ink,
      fontSize: 28,
      fontWeight: FontWeight.w700,
      letterSpacing: -0.5,
    ),
  ),
  inputDecorationTheme: InputDecorationTheme(
    filled: true,
    fillColor: P.background,
    border: OutlineInputBorder(
      borderRadius: BorderRadius.circular(12),
      borderSide: BorderSide.none,
    ),
    enabledBorder: OutlineInputBorder(
      borderRadius: BorderRadius.circular(12),
      borderSide: const BorderSide(color: P.line, width: 0.5),
    ),
    focusedBorder: OutlineInputBorder(
      borderRadius: BorderRadius.circular(12),
      borderSide: const BorderSide(color: P.blue, width: 1.5),
    ),
    contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 13),
  ),
  filledButtonTheme: FilledButtonThemeData(
    style: FilledButton.styleFrom(
      backgroundColor: P.blue,
      foregroundColor: Colors.white,
      elevation: 0,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
      minimumSize: const Size(0, 46),
      textStyle: const TextStyle(fontSize: 15, fontWeight: FontWeight.w600),
    ),
  ),
  outlinedButtonTheme: OutlinedButtonThemeData(
    style: OutlinedButton.styleFrom(
      foregroundColor: P.ink,
      side: const BorderSide(color: P.line, width: 1),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12)),
      minimumSize: const Size(0, 44),
      textStyle: const TextStyle(fontSize: 14, fontWeight: FontWeight.w600),
    ),
  ),
  textButtonTheme: TextButtonThemeData(
    style: TextButton.styleFrom(
      foregroundColor: P.blue,
      textStyle: const TextStyle(fontSize: 14, fontWeight: FontWeight.w600),
    ),
  ),
  chipTheme: ChipThemeData(
    backgroundColor: P.background,
    selectedColor: P.softBlue,
    side: BorderSide.none,
    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
    labelStyle: const TextStyle(fontSize: 12.5, color: P.ink),
  ),
  appBarTheme: const AppBarTheme(
    backgroundColor: P.background,
    surfaceTintColor: Colors.transparent,
    elevation: 0,
    scrolledUnderElevation: 0,
    centerTitle: false,
    titleTextStyle: TextStyle(
      color: P.ink,
      fontSize: 17,
      fontWeight: FontWeight.w600,
    ),
    iconTheme: IconThemeData(color: P.blue),
  ),
);

/// Authentic Apple Health solid card container on systemGroupedBackground (zero muddy drop shadow).
class Panel extends StatelessWidget {
  final Widget child;
  final Color color;
  final EdgeInsets padding;
  final EdgeInsets margin;
  final double radius;
  const Panel({
    super.key,
    required this.child,
    this.color = P.surface,
    this.padding = const EdgeInsets.all(16),
    this.margin = const EdgeInsets.only(bottom: 12),
    this.radius = 16,
  });
  @override
  Widget build(BuildContext context) => Container(
    padding: padding,
    margin: margin,
    decoration: BoxDecoration(
      color: color,
      borderRadius: BorderRadius.circular(radius),
    ),
    child: Material(type: MaterialType.transparency, child: child),
  );
}

/// iOS Inset Grouped list container with crisp left-inset hairline dividers.
class InsetGroup extends StatelessWidget {
  final List<Widget> children;
  final double indent;
  const InsetGroup({super.key, required this.children, this.indent = 16});

  @override
  Widget build(BuildContext context) => Panel(
    padding: EdgeInsets.zero,
    child: Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        for (var i = 0; i < children.length; i++) ...[
          if (i > 0) Divider(height: 0.5, indent: indent, color: P.line),
          children[i],
        ],
      ],
    ),
  );
}

/// Apple Health 2x2 Bento Summary metric card (Proposal 3).
class BentoMetricCard extends StatelessWidget {
  final IconData icon;
  final Color tint;
  final String label;
  final String value;
  final String unit;
  final String? footer;
  final double? progress;
  final List<double>? sparkBars;
  final VoidCallback? onTap;

  const BentoMetricCard({
    super.key,
    required this.icon,
    required this.tint,
    required this.label,
    required this.value,
    this.unit = '',
    this.footer,
    this.progress,
    this.sparkBars,
    this.onTap,
  });

  @override
  Widget build(BuildContext context) => Material(
    color: P.surface,
    borderRadius: BorderRadius.circular(16),
    child: InkWell(
      borderRadius: BorderRadius.circular(16),
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisAlignment: MainAxisAlignment.spaceBetween,
          children: [
            Row(
              children: [
                Icon(icon, size: 16, color: tint),
                const SizedBox(width: 5),
                Expanded(
                  child: Text(
                    label,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: tint,
                      fontSize: 13,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                ),
                const Icon(
                  Icons.chevron_right_rounded,
                  size: 16,
                  color: P.chevron,
                ),
              ],
            ),
            const SizedBox(height: 10),
            Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                FittedBox(
                  fit: BoxFit.scaleDown,
                  alignment: Alignment.centerLeft,
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.baseline,
                    textBaseline: TextBaseline.alphabetic,
                    children: [
                      Text(
                        value,
                        style: const TextStyle(
                          fontSize: 28,
                          fontWeight: FontWeight.w700,
                          color: P.ink,
                          height: 1.05,
                          letterSpacing: -0.6,
                          fontFeatures: [FontFeature.tabularFigures()],
                        ),
                      ),
                      if (unit.isNotEmpty) ...[
                        const SizedBox(width: 3),
                        Text(
                          unit,
                          style: const TextStyle(
                            fontSize: 12.5,
                            fontWeight: FontWeight.w500,
                            color: P.secondary,
                          ),
                        ),
                      ],
                    ],
                  ),
                ),
                if (footer != null) ...[
                  const SizedBox(height: 4),
                  Text(
                    footer!,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(fontSize: 11.5, color: P.secondary),
                  ),
                ],
                if (progress != null) ...[
                  const SizedBox(height: 8),
                  ClipRRect(
                    borderRadius: BorderRadius.circular(99),
                    child: LinearProgressIndicator(
                      value: progress!.clamp(0, 1),
                      minHeight: 5,
                      color: tint,
                      backgroundColor: P.track,
                    ),
                  ),
                ],
                if (sparkBars != null && sparkBars!.isNotEmpty) ...[
                  const SizedBox(height: 8),
                  SizedBox(
                    height: 24,
                    width: double.infinity,
                    child: CustomPaint(
                      painter: MicroBarPainter(sparkBars!, tint),
                    ),
                  ),
                ],
              ],
            ),
          ],
        ),
      ),
    ),
  );
}

/// Crisp 7-bar rounded capsule micro-chart matching Apple Health Summary cards.
class MicroBarPainter extends CustomPainter {
  final List<double> values;
  final Color color;
  MicroBarPainter(this.values, this.color);

  @override
  void paint(Canvas canvas, Size size) {
    if (values.isEmpty) return;
    final maxVal = values.fold<double>(1, (a, b) => b > a ? b : a);
    final count = values.length;
    final slot = size.width / count;
    final barW = (slot * 0.56).clamp(4.0, 9.0);
    final trackPaint = Paint()..color = P.track;
    for (var i = 0; i < count; i++) {
      final x = i * slot + (slot - barW) / 2;
      final trackRect = RRect.fromRectAndRadius(
        Rect.fromLTWH(x, 0, barW, size.height),
        Radius.circular(barW / 2),
      );
      canvas.drawRRect(trackRect, trackPaint);
      final frac = (values[i] / maxVal).clamp(0.12, 1.0);
      final h = size.height * frac;
      final barRect = RRect.fromRectAndRadius(
        Rect.fromLTWH(x, size.height - h, barW, h),
        Radius.circular(barW / 2),
      );
      canvas.drawRRect(
        barRect,
        Paint()..color = i == count - 1 ? color : color.withValues(alpha: 0.38),
      );
    }
  }

  @override
  bool shouldRepaint(covariant MicroBarPainter old) =>
      old.values != values || old.color != color;
}

/// Apple Health Highlights horizontal comparison bar (Today vs 7-day baseline).
class HighlightCompareBar extends StatelessWidget {
  final String primaryLabel;
  final String primaryValue;
  final double primaryFraction;
  final Color primaryColor;
  final String baselineLabel;
  final String baselineValue;
  final double baselineFraction;

  const HighlightCompareBar({
    super.key,
    required this.primaryLabel,
    required this.primaryValue,
    required this.primaryFraction,
    required this.primaryColor,
    required this.baselineLabel,
    required this.baselineValue,
    required this.baselineFraction,
  });

  @override
  Widget build(BuildContext context) => Column(
    children: [
      _barRow(primaryLabel, primaryValue, primaryFraction, primaryColor, primaryColor),
      const SizedBox(height: 8),
      _barRow(
        baselineLabel,
        baselineValue,
        baselineFraction,
        const Color(0x473C3C43),
        P.secondary,
      ),
    ],
  );

  Widget _barRow(
    String label,
    String value,
    double fraction,
    Color barColor,
    Color labelColor,
  ) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Text(
            label,
            style: TextStyle(
              fontSize: 12,
              fontWeight: FontWeight.w600,
              color: labelColor,
            ),
          ),
          Text(
            value,
            style: const TextStyle(
              fontSize: 12,
              color: P.secondary,
              fontFeatures: [FontFeature.tabularFigures()],
            ),
          ),
        ],
      ),
      const SizedBox(height: 4),
      ClipRRect(
        borderRadius: BorderRadius.circular(99),
        child: LinearProgressIndicator(
          value: fraction.clamp(0.05, 1.0),
          minHeight: 8,
          color: barColor,
          backgroundColor: P.track,
        ),
      ),
    ],
  );
}

class PageBody extends StatelessWidget {
  final List<Widget> children;
  final Future<void> Function()? refresh;
  final bool readOnly;
  const PageBody({
    super.key,
    required this.children,
    this.refresh,
    this.readOnly = false,
  });
  @override
  Widget build(BuildContext context) {
    final body = ListView(
      padding: EdgeInsets.fromLTRB(
        16,
        10,
        16,
        MediaQuery.paddingOf(context).bottom + 132,
      ),
      physics: const AlwaysScrollableScrollPhysics(),
      children: readOnly
          ? children
                .map(
                  (child) => ExcludeFocus(child: AbsorbPointer(child: child)),
                )
                .toList()
          : children,
    );
    return refresh == null
        ? body
        : RefreshIndicator(onRefresh: refresh!, color: P.blue, child: body);
  }
}

/// iOS Large Title header (eyebrow date/context above, crisp 30pt bold title below).
Widget title(String text, {String? subtitle, Widget? trailing}) => Padding(
  padding: const EdgeInsets.only(top: 4, bottom: 14),
  child: Row(
    crossAxisAlignment: CrossAxisAlignment.end,
    children: [
      Expanded(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (subtitle != null && subtitle.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(bottom: 2),
                child: Text(
                  subtitle,
                  style: const TextStyle(
                    color: P.secondary,
                    fontSize: 12,
                    fontWeight: FontWeight.w600,
                    letterSpacing: 0.2,
                  ),
                ),
              ),
            Text(
              text,
              style: const TextStyle(
                fontSize: 30,
                fontWeight: FontWeight.w700,
                color: P.ink,
                letterSpacing: -0.6,
                height: 1.12,
              ),
            ),
          ],
        ),
      ),
      if (trailing != null) ...[const SizedBox(width: 8), trailing],
    ],
  ),
);

Widget section(String text, {Widget? trailing}) => Padding(
  padding: const EdgeInsets.only(top: 6, bottom: 10),
  child: Row(
    children: [
      Expanded(
        child: Text(
          text,
          style: const TextStyle(
            fontSize: 19,
            fontWeight: FontWeight.w700,
            color: P.ink,
            letterSpacing: -0.3,
          ),
        ),
      ),
      ?trailing,
    ],
  ),
);

Widget note(String text, {Color color = P.secondary}) => Padding(
  padding: const EdgeInsets.symmetric(vertical: 4),
  child: Text(text, style: TextStyle(fontSize: 12.5, height: 1.45, color: color)),
);

Widget pill(
  String text, {
  Color color = P.blue,
  Color? background,
  VoidCallback? onTap,
}) {
  final bg = background ?? color.withValues(alpha: 0.12);
  return Material(
    color: bg,
    borderRadius: BorderRadius.circular(20),
    child: InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(20),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 6),
        child: Text(
          text,
          style: TextStyle(
            color: color,
            fontSize: 12,
            fontWeight: FontWeight.w600,
          ),
        ),
      ),
    ),
  );
}

Widget action(
  String text,
  VoidCallback? onTap, {
  Color color = P.blue,
  IconData? icon,
}) => SizedBox(
  width: double.infinity,
  child: FilledButton.icon(
    style: FilledButton.styleFrom(backgroundColor: color),
    onPressed: onTap,
    icon: Icon(icon ?? Icons.arrow_forward_rounded, size: 17),
    label: Text(text),
  ),
);

Widget metric(
  String label,
  dynamic value, {
  String unit = '',
  Color color = P.ink,
  int digits = 0,
}) => Column(
  mainAxisSize: MainAxisSize.min,
  children: [
    FittedBox(
      fit: BoxFit.scaleDown,
      child: Text(
        '${display(value, digits)}${unit.isEmpty ? '' : ' $unit'}',
        style: TextStyle(
          color: color,
          fontSize: 22,
          fontWeight: FontWeight.w700,
          letterSpacing: -0.4,
          fontFeatures: const [FontFeature.tabularFigures()],
        ),
      ),
    ),
    const SizedBox(height: 3),
    Text(label, style: const TextStyle(fontSize: 11.5, color: P.secondary)),
  ],
);

/// Apple Health Inset Action Row Card (replaces garish full-color flat blocks).
Widget banner(
  String heading,
  String subtitle,
  IconData icon,
  VoidCallback onTap, {
  Color color = P.blue,
}) => Padding(
  padding: const EdgeInsets.only(bottom: 12),
  child: Material(
    borderRadius: BorderRadius.circular(16),
    color: P.surface,
    child: InkWell(
      borderRadius: BorderRadius.circular(16),
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
        child: Row(
          children: [
            Container(
              width: 38,
              height: 38,
              decoration: BoxDecoration(
                color: color.withValues(alpha: 0.12),
                borderRadius: BorderRadius.circular(11),
              ),
              child: Icon(icon, color: color, size: 21),
            ),
            const SizedBox(width: 13),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    heading,
                    style: const TextStyle(
                      color: P.ink,
                      fontWeight: FontWeight.w600,
                      fontSize: 15,
                    ),
                  ),
                  const SizedBox(height: 2),
                  Text(
                    subtitle,
                    style: const TextStyle(color: P.secondary, fontSize: 12),
                  ),
                ],
              ),
            ),
            const Icon(Icons.chevron_right_rounded, color: P.chevron, size: 20),
          ],
        ),
      ),
    ),
  ),
);

void message(BuildContext context, Object value) => ScaffoldMessenger.of(
  context,
).showSnackBar(SnackBar(content: Text(value.toString())));

Future<void> runTask(
  BuildContext context,
  Future<void> Function() task, {
  VoidCallback? onConflict,
  String conflictLabel = '读取最新数据',
}) async {
  try {
    await task();
  } on Exception catch (error) {
    if (!context.mounted) return;
    if (error is ApiException &&
        error.code == 'VERSION_CONFLICT' &&
        onConflict != null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(error.toString()),
          action: SnackBarAction(label: conflictLabel, onPressed: onConflict),
        ),
      );
    } else {
      message(context, error);
    }
  }
}

Future<bool> confirm(
  BuildContext context,
  String heading,
  String content, {
  String label = '确认',
}) async =>
    await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: Text(heading),
        content: SingleChildScrollView(child: Text(content)),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(c, true),
            child: Text(label),
          ),
        ],
      ),
    ) ??
    false;

class RemoteData<T> extends StatefulWidget {
  final int revision;
  final Future<T> Function() load;
  final Widget Function(T) builder;
  final Widget Function(Object)? errorBuilder;
  const RemoteData({
    super.key,
    required this.revision,
    required this.load,
    required this.builder,
    this.errorBuilder,
  });
  @override
  State<RemoteData<T>> createState() => _RemoteDataState<T>();
}

class _RemoteDataState<T> extends State<RemoteData<T>> {
  late Future<T> future;
  @override
  void initState() {
    super.initState();
    future = widget.load();
  }

  @override
  void didUpdateWidget(covariant RemoteData<T> oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.revision != widget.revision) future = widget.load();
  }

  @override
  Widget build(BuildContext context) => FutureBuilder<T>(
    future: future,
    builder: (context, snapshot) {
      if (snapshot.hasError) {
        if (widget.errorBuilder != null) {
          return widget.errorBuilder!(snapshot.error!);
        }
        return Center(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Panel(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  const Icon(Icons.cloud_off_rounded, size: 40, color: P.muted),
                  const SizedBox(height: 12),
                  Text(snapshot.error.toString(), textAlign: TextAlign.center),
                  const SizedBox(height: 14),
                  action('重新连接', () => setState(() => future = widget.load())),
                ],
              ),
            ),
          ),
        );
      }
      if (!snapshot.hasData) {
        return const Center(child: CircularProgressIndicator(color: P.blue));
      }
      return widget.builder(snapshot.data as T);
    },
  );
}
