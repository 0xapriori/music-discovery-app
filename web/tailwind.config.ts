import type { Config } from "tailwindcss";

const v = (name: string) => `rgb(var(--${name}) / <alpha-value>)`;

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  darkMode: "media",
  theme: {
    extend: {
      colors: {
        paper: v("paper"),
        card: v("card"),
        ink: v("ink"),
        muted: v("muted"),
        line: v("line"),
        stock: v("stock"),
        "stock-ink": v("stock-ink"),
        sticker: v("sticker"),
        "sticker-ink": v("sticker-ink"),
        alert: v("alert"),
      },
      fontFamily: {
        serif: ['"Iowan Old Style"', "ui-serif", '"New York"', '"Palatino Linotype"', "Palatino", "Georgia", "serif"],
        sans: ["system-ui", "-apple-system", "BlinkMacSystemFont", '"Segoe UI"', "Roboto", "Helvetica", "Arial", "sans-serif"],
      },
      maxWidth: {
        column: "30rem",
      },
    },
  },
  plugins: [],
} satisfies Config;
