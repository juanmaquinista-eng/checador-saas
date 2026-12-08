import 'package:material_ui/material_ui.dart';

const brandBlue = Color(0xFF2E6BE6);
const brandNavy = Color(0xFF101827);
const okGreen = Color(0xFF15966A);
const dangerRed = Color(0xFFC8414F);
const warnAmber = Color(0xFFB7791F);
const ink = Color(0xFF172033);
const muted = Color(0xFF5F6B80);
const surface = Color(0xFFF3F6FB);

ThemeData buildTheme() {
  final scheme = ColorScheme.fromSeed(seedColor: brandBlue, primary: brandBlue, surface: Colors.white);
  // Button labels start from the platform's label style (Roboto / San Francisco) so they keep its font.
  final label = ThemeData(colorScheme: scheme).textTheme.labelLarge ?? const TextStyle();
  return ThemeData(
    colorScheme: scheme,
    scaffoldBackgroundColor: surface,
    appBarTheme: const AppBarTheme(backgroundColor: surface, foregroundColor: ink, elevation: 0, centerTitle: false,
        scrolledUnderElevation: 0),
    cardTheme: CardThemeData(
      color: Colors.white,
      elevation: 0,
      margin: EdgeInsets.zero,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18), side: const BorderSide(color: Color(0xFFE3E8F0))),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        minimumSize: const Size.fromHeight(56),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
        textStyle: label.copyWith(fontSize: 17, fontWeight: FontWeight.w700),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        minimumSize: const Size.fromHeight(52),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
        side: const BorderSide(color: Color(0xFFCDD6E4)),
        foregroundColor: ink,
        textStyle: label.copyWith(fontSize: 16, fontWeight: FontWeight.w600),
      ),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: Colors.white,
      border: OutlineInputBorder(borderRadius: BorderRadius.circular(12)),
      enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(12), borderSide: const BorderSide(color: Color(0xFFD7DEE9))),
    ),
    snackBarTheme: const SnackBarThemeData(behavior: SnackBarBehavior.floating),
  );
}

class BrandMark extends StatelessWidget {
  const BrandMark({super.key, this.size = 56});
  final double size;
  @override
  Widget build(BuildContext context) => Container(
        width: size,
        height: size,
        decoration: BoxDecoration(color: brandNavy, borderRadius: BorderRadius.circular(size * .28)),
        alignment: Alignment.center,
        child: Text('CIT', style: TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: size * .3, letterSpacing: -.5)),
      );
}

class Notice extends StatelessWidget {
  const Notice(this.text, {super.key, this.color = warnAmber, this.icon = Icons.info_outline});
  final String text;
  final Color color;
  final IconData icon;
  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(color: color.withValues(alpha: .09), borderRadius: BorderRadius.circular(14),
            border: Border.all(color: color.withValues(alpha: .3))),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(icon, color: color, size: 22),
          const SizedBox(width: 10),
          Expanded(child: Text(text, style: const TextStyle(fontSize: 15, height: 1.35, color: ink))),
        ]),
      );
}
