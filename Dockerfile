FROM python:3.12-slim
WORKDIR /app
COPY . .
ENV PORT=8080
ENV ERP_DB_PATH=/tmp/erp_demo.db
EXPOSE 8080
CMD ["python", "-m", "app.api"]
