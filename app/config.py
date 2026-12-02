"""应用配置：数据库路径可通过环境变量覆盖，便于测试与容器部署。"""
import os

DB_PATH = os.environ.get("BROADCAST_DB_PATH", "/data/broadcast.db")
