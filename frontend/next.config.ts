import type { NextConfig } from "next";

// API de validation FastAPI (app.review_main, ADR-027). Lue au build : les
// réécritures sont figées par `next build`.
const reviewApiUrl = (process.env.REVIEW_API_URL ?? "http://localhost:8001").replace(/\/$/, "");

const nextConfig: NextConfig = {
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  // Le navigateur ne voit qu'une origine : pas de CORS, et les cookies
  // SameSite=Strict de la session passent
  async rewrites() {
    return [{ source: "/api/review/:path*", destination: `${reviewApiUrl}/api/review/:path*` }];
  },
};

export default nextConfig;
