# Báo cáo phân tích: API Khởi tạo phiếu kho vận

**Endpoint:** `POST /inventories`
**Mục tiêu:** Vận dụng SQLAlchemy ORM để triển khai lệnh SELECT kiểm tra trước khi INSERT, tránh lỗi `IntegrityError` khi ghi trùng dữ liệu.

---

## Phần 1: Báo cáo phân tích bài toán

### 1.1. Phân tích Input/Output

**Pydantic Model đầu vào** — chỉ cho phép Client gửi đúng 2 trường nghiệp vụ, tuyệt đối không cho phép Client tự ý gửi `id` (trường này do MySQL tự sinh qua `AUTO_INCREMENT`):

```python
class InventoryCreate(BaseModel):
    warehouse_code: str
    location: str
```

**Cấu trúc phản hồi công khai:**

| Trường hợp | Status Code | Nội dung trả về |
|---|---|---|
| Tạo thành công | `201 Created` | `{"id", "warehouse_code", "location"}` |
| Mã kho đã tồn tại | `400 Bad Request` | `{"detail": "Mã kho vận đã tồn tại trên hệ thống, không thể tạo trùng"}` |
| Lỗi hệ thống không lường trước | `500 Internal Server Error` | Thông báo chung chung, không lộ Stack Trace (OWASP A05) |

### 1.2. Thiết kế thuật toán tuần tự (mã giả)

Nguyên tắc cốt lõi: **"SELECT trước, INSERT sau"** — không được để MySQL tự phát hiện trùng lặp thông qua `IntegrityError`, vì như vậy transaction đã bị lỗi giữa chừng, tốn kém tài nguyên và khó kiểm soát rollback. Backend phải chủ động kiểm tra trước.

```
HÀM warehouse_code_exists(db, warehouse_code):
    KẾT QUẢ = db.query(InventoryModel)
                .filter(InventoryModel.warehouse_code == warehouse_code)
                .first()
    TRẢ VỀ (KẾT QUẢ khác None)


HÀM create_inventory(inventory_data, db):
    BƯỚC 1: Gọi warehouse_code_exists(db, inventory_data.warehouse_code)

    BƯỚC 2: NẾU tồn tại == True:
                NÉM HTTPException(400, "Mã kho vận đã tồn tại trên hệ thống,
                                        không thể tạo trùng")
                DỪNG xử lý tại đây (chưa chạm tới db.add())

    BƯỚC 3: NẾU tồn tại == False:
                Tạo object InventoryModel mới từ dữ liệu Client gửi
                db.add(object mới)
                TRY:
                    db.commit()      # Ghi thật xuống MySQL
                    db.refresh(obj)  # Lấy lại id tự sinh
                CATCH IntegrityError:   # Lớp bảo vệ thứ 2 (race condition)
                    db.rollback()
                    NÉM HTTPException(400, "Mã kho vận đã tồn tại...")

    BƯỚC 4: TRẢ VỀ 201 Created + dữ liệu vừa tạo
```

**Lưu ý về Race Condition:** Bước SELECT-rồi-INSERT không phải là tuyệt đối an toàn 100% (nếu 2 request đến gần như đồng thời, cả 2 đều SELECT thấy "chưa tồn tại" trước khi request nào kịp commit). Vì vậy thiết kế vẫn giữ khối `try/except IntegrityError` làm **lớp phòng thủ thứ hai**, dựa vào ràng buộc `unique=True` ở tầng database — đây là lớp bảo vệ đáng tin cậy nhất vì MySQL xử lý tuần tự ở tầng engine.

---

## Phần 2: Triển khai mã nguồn hoàn chỉnh

```python
import logging
from fastapi import FastAPI, HTTPException, Depends, status
from pydantic import BaseModel
from sqlalchemy import create_engine, Column, Integer, String
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import declarative_base, sessionmaker, Session

logger = logging.getLogger("uvicorn.error")

# ==================== CẤU HÌNH DATABASE ====================
DATABASE_URL = "mysql+pymysql://root:password@localhost:3306/ecommerce_db"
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
```

---

## Sơ đồ luồng xử lý (ASCII)

```
Client POST /inventories {"warehouse_code": "WH-HN-01", "location": "..."}
      |
      v
warehouse_code_exists(db, "WH-HN-01")?  <- SELECT ... WHERE warehouse_code = ?
      |
  +---+----+
 Co         Khong
(trung)     (chua co)
  |             |
  v             v
raise 400    db.add(new_inventory)
"da ton        |
tai..."        v
             try: db.commit() + db.refresh()
                  |
              +---+------------+
        IntegrityError    Thanh cong
        (race condition)       |
              |                v
              v         return 201 Created
        db.rollback()
        raise 400
        "da ton tai..."
```

---

## Ba điểm mấu chốt của bài toán này

1. **"SELECT trước, INSERT sau"** giúp API trả lỗi nghiệp vụ rõ ràng (`400` + thông điệp cụ thể) thay vì để MySQL ném `IntegrityError` thô làm sập luồng.
2. **Ràng buộc `unique=True` ở tầng Model vẫn phải giữ lại** như lớp phòng thủ cuối cùng — vì kiểm tra ở tầng ứng dụng (Bước 1) không loại trừ hoàn toàn race condition khi có nhiều request đồng thời.
3. **Session luôn phải `rollback()`** trước khi `raise` exception nghiệp vụ, để đảm bảo transaction không bị treo ở trạng thái lỗi (dirty state) cho lần dùng session tiếp theo.
