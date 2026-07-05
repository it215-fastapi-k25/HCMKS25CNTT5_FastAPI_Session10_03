import logging
from fastapi import FastAPI, HTTPException, Depends, status
from pydantic import BaseModel
from sqlalchemy import create_engine, Column, Integer, String
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import declarative_base, sessionmaker, Session

logger = logging.getLogger("uvicorn.error")

# ==================== CẤU HÌNH DATABASE ====================
DATABASE_URL = "mysql+pymysql://root:Quocthinh3010%40@localhost/ecommerce_db"
engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


# ==================== MODEL (ORM) ====================
class InventoryModel(Base):
    __tablename__ = "inventories"

    id = Column(Integer, primary_key=True)
    warehouse_code = Column(String(50), unique=True, nullable=False)  # Khóa duy nhất
    location = Column(String(100), nullable=False)


# ==================== SCHEMA (Pydantic) ====================
class InventoryCreate(BaseModel):
    warehouse_code: str
    location: str


# ==================== DEPENDENCY: SESSION AN TOÀN ====================
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()  # Luôn giải phóng connection về pool, kể cả khi có lỗi


# ==================== HELPER FUNCTIONS ====================
def find_inventory_by_warehouse_code(db: Session, warehouse_code: str):
    """Tra cứu bản ghi theo mã kho. Trả về None nếu không tìm thấy."""
    return (
        db.query(InventoryModel)
        .filter(InventoryModel.warehouse_code == warehouse_code)
        .first()
    )


def warehouse_code_exists(db: Session, warehouse_code: str) -> bool:
    """Kiểm tra sự tồn tại của mã kho trước khi ghi dữ liệu mới (SELECT trước)."""
    return find_inventory_by_warehouse_code(db, warehouse_code) is not None


# ==================== APP ====================
app = FastAPI()


@app.post("/inventories", status_code=status.HTTP_201_CREATED)
def create_inventory(payload: InventoryCreate, db: Session = Depends(get_db)):
    # BƯỚC 1: SELECT trước - kiểm tra trùng lặp chủ động (Lớp bảo vệ 1)
    if warehouse_code_exists(db, payload.warehouse_code):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã kho vận đã tồn tại trên hệ thống, không thể tạo trùng",
        )

    # BƯỚC 2: Khởi tạo object mới và đưa vào Session
    new_inventory = InventoryModel(
        warehouse_code=payload.warehouse_code,
        location=payload.location,
    )
    db.add(new_inventory)

    # BƯỚC 3: Ghi thật xuống MySQL, có phòng thủ Race Condition (Lớp bảo vệ 2)
    try:
        db.commit()
        db.refresh(new_inventory)
    except IntegrityError:
        # Trường hợp 2 request gửi gần như đồng thời, cùng vượt qua bước SELECT
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mã kho vận đã tồn tại trên hệ thống, không thể tạo trùng",
        )
    except SQLAlchemyError:
        # Lỗi hệ thống không lường trước - không lộ Stack Trace (OWASP A05)
        db.rollback()
        logger.exception(
            f"Lỗi ghi database khi tạo inventory warehouse_code={payload.warehouse_code}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Đã có lỗi xảy ra ở hệ thống, vui lòng thử lại sau",
        )

    # BƯỚC 4: Trả về kết quả thành công
    return {
        "id": new_inventory.id,
        "warehouse_code": new_inventory.warehouse_code,
        "location": new_inventory.location,
    }