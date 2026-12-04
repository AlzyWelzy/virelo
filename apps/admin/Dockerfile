# SPDX-License-Identifier: AGPL-3.0-or-later
# Virelo admin console (superadmin), served at /admin via basePath.

FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

FROM node:22-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:22-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production \
    HOSTNAME=0.0.0.0 \
    PORT=3000 \
    NEXT_TELEMETRY_DISABLED=1
RUN addgroup -S -g 1001 virelo && adduser -S -u 1001 -G virelo virelo
COPY --from=build --chown=virelo:virelo /app/.next/standalone ./
COPY --from=build --chown=virelo:virelo /app/.next/static ./.next/static
COPY --from=build --chown=virelo:virelo /app/public ./public
USER virelo
EXPOSE 3000
CMD ["node", "server.js"]
