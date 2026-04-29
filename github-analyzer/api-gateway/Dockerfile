FROM node:20-alpine
WORKDIR /app
COPY package.json /app/package.json
COPY package-lock.json /app/package-lock.json
RUN npm install
COPY prisma /app/prisma
RUN npx prisma generate --schema=/app/prisma/schema.prisma
COPY src /app/src
EXPOSE 3000
CMD ["node", "src/app.js"]
