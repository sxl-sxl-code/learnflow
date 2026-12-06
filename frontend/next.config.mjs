/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // Allow an isolated preview build alongside an already running app.
  distDir: process.env.NEXT_DIST_DIR || ".next",
  output: "standalone",
  experimental: {
    // Avoid spawning the TypeScript CLI through the Windows npm shim in WSL.
    useTypeScriptCli: false,
  },
};

export default nextConfig;
