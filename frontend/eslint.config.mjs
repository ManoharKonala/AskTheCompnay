// ESLint 9 flat config. Next.js 16 removed `next lint`, so `npm run lint` calls ESLint directly.
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const config = [
  ...nextVitals,
  ...nextTs,
  { ignores: [".next/**", "out/**", "build/**", "next-env.d.ts"] },
];

export default config;
