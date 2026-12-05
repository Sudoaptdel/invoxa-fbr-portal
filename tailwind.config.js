/** Invoxa design tokens — soft, rounded, low-contrast fintech. */
module.exports = {
  content: ["./templates/**/*.html"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        // Muted sage/mint green — brand, interactive, accepted/success.
        primary: {
          50: "#F1F8F1",
          100: "#E1F0E2",
          200: "#C3E1C6",
          300: "#9ECFA3",
          400: "#7BBF82",
          500: "#5CA867",
          600: "#4A8F54",
          700: "#3B7243",
          800: "#2E5A35",
          900: "#25462A",
        },
        // Warm off-white — backgrounds and surface separation only.
        secondary: {
          50: "#FAFBF9",
          100: "#F5F9F5",
          200: "#EDF3ED",
          300: "#E2EAE1",
          400: "#CBD6C9",
        },
        // Neutral scale for text and borders.
        gray: {
          50: "#F8F9F8",
          100: "#EEF0EE",
          200: "#E1E4E1",
          300: "#C7CCC7",
          400: "#9AA29A",
          500: "#707870",
          600: "#565D56",
          700: "#3F443F",
          800: "#2A2E2A",
          900: "#1A1D1A",
        },
        // Dark-mode surfaces.
        night: {
          bg: "#12140F",
          surface: "#1B1F19",
          alt: "#232821",
          border: "#2E342C",
          text: "#EDEFEA",
          muted: "#9AA39A",
        },
        // Functional accents — meaning-carrying elements only.
        fn: {
          amber: { bg: "#FDF1DC", fg: "#E0A23B" },
          blue: { bg: "#E3EEFB", fg: "#4C86D6" },
          violet: { bg: "#EFE7FA", fg: "#8A5FCB" },
          rose: { bg: "#FCEAEA", fg: "#D65C5C" },
          green: { bg: "#E4F3E5", fg: "#4A8F54" },
        },
        // Marketing landing accent (Linear/Vercel-style emerald).
        brand: {
          DEFAULT: "#10B98E",
          dark: "#0E9F7B",
          light: "#ECFDF5",
        },
      },
      fontFamily: {
        sans: [
          "Inter",
          "ui-sans-serif",
          "system-ui",
          "Segoe UI",
          "Helvetica",
          "Arial",
          "sans-serif",
        ],
      },
      borderRadius: {
        card: "20px",
        "card-inner": "14px",
        btn: "12px",
        input: "10px",
        chip: "10px",
      },
      boxShadow: {
        card: "0 1px 2px rgba(20,30,20,0.04), 0 8px 24px -12px rgba(20,30,20,0.10)",
        tooltip: "0 4px 16px -4px rgba(20,30,20,0.18)",
      },
      width: {
        sidebar: "232px",
        rpanel: "300px",
      },
    },
  },
  plugins: [],
};
