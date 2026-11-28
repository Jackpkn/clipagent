# Tori Website

Product website and interactive playground for [Tori](../README.md), built with Next.js 16, Tailwind CSS v4, shadcn/ui, and Paper Shaders.

## Development

```bash
pnpm install
pnpm dev
```

## Verification

```bash
pnpm typecheck
pnpm lint
pnpm build
```

## Deploying to Vercel

- Set **Root Directory** to `website`.
- Optional: set `NEXT_PUBLIC_SITE_URL` to your custom production domain (otherwise Vercel's `VERCEL_PROJECT_PRODUCTION_URL` is used automatically for canonical URLs, `sitemap.xml`, `robots.txt`, and Open Graph tags).
