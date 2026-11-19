# Build context: repository root.  docker build -f apps/web/Dockerfile .
FROM node:26-slim AS build
WORKDIR /repo
COPY package.json package-lock.json ./
COPY apps/control/package.json apps/control/
COPY apps/web/package.json apps/web/
RUN npm ci --workspace apps/web
COPY apps/web apps/web
RUN npm run build --workspace apps/web

FROM caddy:2-alpine
COPY apps/web/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /repo/apps/web/dist /srv
EXPOSE 80 443
