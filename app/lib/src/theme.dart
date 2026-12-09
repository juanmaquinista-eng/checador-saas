import 'package:material_ui/material_ui.dart';

// Same palette and faces as the Hub panel (Cobalt): cool paper, graphite ink, one brand blue.
const brandBlue = Color(0xFF2E6BE6);
const brandNavy = Color(0xFF141B29);
const okGreen = Color(0xFF137A57);
const dangerRed = Color(0xFFB8323F);
const warnAmber = Color(0xFF94600F);
const ink = Color(0xFF161E2C);
const muted = Color(0xFF545E70);
const surface = Color(0xFFF3F6FA);
const line = Color(0xFFE1E6EE);
const edge = Color(0xFF858D9B); // field and button edges: 3:1 against white
const onDarkMuted = Color(0xFFB9C3D3);
const onDarkError = Color(0xFFFFB4B4);
const bodyFont = 'IBM Plex Sans';
const displayFont = 'Familjen Grotesk';
// Heads and figures: one weight, one colour.
const display = TextStyle(fontFamily: displayFont, fontWeight: FontWeight.w600, color: ink, letterSpacing: -.3, height: 1.15);

ThemeData buildTheme() {
  final scheme = ColorScheme.fromSeed(seedColor: brandBlue, primary: brandBlue, surface: Colors.white, onSurface: ink);
  final base = ThemeData(colorScheme: scheme, fontFamily: bodyFont);
  final label = (base.textTheme.labelLarge ?? const TextStyle()).copyWith(fontFamily: bodyFont, fontWeight: FontWeight.w600);
  return base.copyWith(
    scaffoldBackgroundColor: surface,
    textTheme: base.textTheme.apply(bodyColor: ink, displayColor: ink),
    appBarTheme: const AppBarTheme(backgroundColor: surface, foregroundColor: ink, elevation: 0, centerTitle: false,
        scrolledUnderElevation: 0, titleTextStyle: TextStyle(fontFamily: displayFont, fontWeight: FontWeight.w600, fontSize: 19, color: ink)),
    cardTheme: CardThemeData(
      color: Colors.white,
      elevation: 0,
      margin: EdgeInsets.zero,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(12), side: const BorderSide(color: line)),
    ),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        minimumSize: const Size.fromHeight(56),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
        textStyle: label.copyWith(fontSize: 17),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        minimumSize: const Size.fromHeight(52),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
        side: const BorderSide(color: edge),
        foregroundColor: ink,
        textStyle: label.copyWith(fontSize: 16),
      ),
    ),
    textButtonTheme: TextButtonThemeData(style: TextButton.styleFrom(textStyle: label)),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: Colors.white,
      border: OutlineInputBorder(borderRadius: BorderRadius.circular(8)),
      enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(8), borderSide: const BorderSide(color: edge)),
      focusedBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(8), borderSide: const BorderSide(color: brandBlue, width: 2)),
    ),
    navigationBarTheme: NavigationBarThemeData(
      backgroundColor: Colors.white,
      indicatorColor: brandBlue.withValues(alpha: .12),
      labelTextStyle: WidgetStateProperty.resolveWith((s) => TextStyle(fontFamily: bodyFont, fontSize: 13, color: ink,
          fontWeight: s.contains(WidgetState.selected) ? FontWeight.w600 : FontWeight.w400)),
    ),
    dividerTheme: const DividerThemeData(color: line),
    snackBarTheme: const SnackBarThemeData(behavior: SnackBarBehavior.floating, backgroundColor: brandNavy),
  );
}

class BrandMark extends StatelessWidget {
  const BrandMark({super.key, this.size = 56});
  final double size;
  @override
  Widget build(BuildContext context) => Container(
        width: size,
        height: size,
        decoration: BoxDecoration(color: brandBlue, borderRadius: BorderRadius.circular(size * .22)),
        alignment: Alignment.center,
        child: Text('CIT', style: TextStyle(fontFamily: displayFont, color: Colors.white, fontWeight: FontWeight.w600, fontSize: size * .32, letterSpacing: -.5)),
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
        decoration: BoxDecoration(color: color.withValues(alpha: .09), borderRadius: BorderRadius.circular(10),
            border: Border.all(color: color.withValues(alpha: .3))),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(icon, color: color, size: 22),
          const SizedBox(width: 10),
          Expanded(child: Text(text, style: const TextStyle(fontSize: 15, height: 1.35, color: ink))),
        ]),
      );
}
