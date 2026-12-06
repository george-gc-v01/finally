import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: {
          950: "#090c10",
          900: "#0d1117",
          850: "#11161d",
          800: "#161b22",
          700: "#1f2630",
          600: "#2a323d",
          500: "#3a434f",
        },
        line: "#262d36",
        muted: "#7d8590",
        text: "#d6dbe1",
        accent: "#ecad0a",
        primary: "#209dd7",
        secondary: "#753991",
        up: "#2fbf71",
        down: "#f0524f",
      },
      fontFamily: {
        mono: ['"JetBrains Mono"', '"IBM Plex Mono"', "ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"],
        sans: ['"Inter"', '"Segoe UI"', "system-ui", "-apple-system", "Roboto", "sans-serif"],
      },
      fontSize: { "2xs": ["10px", "14px"] },
    },
  },
  plugins: [],
};
export default config;
