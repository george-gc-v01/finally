/** @type {import('next').NextConfig} */
const isDev = process.env.NODE_ENV === "development";
// In development, proxy /api to a locally running backend (default http://localhost:8000).
const backend = process.env.FINALLY_BACKEND_URL || "http://localhost:8000";

const nextConfig = {
  reactStrictMode: true,
  images: { unoptimized: true },
  ...(isDev
    ? {
        async rewrites() {
          return [{ source: "/api/:path*", destination: `${backend}/api/:path*` }];
        },
      }
    : { output: "export" }),
};

export default nextConfig;
