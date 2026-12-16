# Static build of the explorer, served by nginx. The data exports in public/data come from
# `make export` on the host (they are gitignored), so run that before building the image.
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ARG BASE_PATH=./
ENV BASE_PATH=${BASE_PATH}
RUN test -f public/data/manifest.json || (echo "web/public/data is missing: run 'make export' first" && exit 1)
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
