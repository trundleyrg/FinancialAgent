"""
PDF处理API路由
"""
import os
from pathlib import Path
from typing import Annotated
from fastapi import APIRouter, UploadFile, File, HTTPException, Query, BackgroundTasks, Depends
from fastapi.responses import FileResponse

from ui.backend.core.config import UPLOAD_DIR, ALLOWED_EXTENSIONS, MAX_FILE_SIZE
from ui.backend.models.schemas import ProcessResult, TableInfo, CompanyInfo
from ui.backend.services.pdf_service import PDFService
from ui.backend.services.db_service import DatabaseService

router = APIRouter(prefix="/pdf", tags=["PDF处理"])


def get_pdf_service(
    db_type: Annotated[str, Query(description="数据库类型")] = "duckdb"
) -> PDFService:
    """PDF服务依赖注入"""
    return PDFService(db_type=db_type)


@router.post("/upload", response_model=ProcessResult)
def upload_and_process_pdf(
    background_tasks: BackgroundTasks,
    service: Annotated[PDFService, Depends(get_pdf_service)],
    file: UploadFile = File(..., description="PDF文件"),
):
    """
    上传PDF文件并处理

    1. 保存上传的PDF文件
    2. 提取财务报表
    3. 保存到数据库
    4. 生成Excel下载链接

    优化：
    - 上传成功后自动清除数据库查询缓存
    - 顺带清理过期临时目录
    - 路由为普通 def：process_pdf 是长 CPU 任务，FastAPI 会自动
      放入线程池执行，避免阻塞事件循环（async def 中直接调用
      同步长任务会卡死其他请求）
    """
    # 检查文件类型
    if not file.filename or not any(file.filename.lower().endswith(ext) for ext in ALLOWED_EXTENSIONS):
        raise HTTPException(status_code=400, detail="只支持PDF文件")

    # 安全检查：验证文件名
    safe_filename = file.filename.replace("..", "").replace("/", "").replace("\\", "")
    if not safe_filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="只支持PDF文件")

    # 创建临时文件
    file_id = os.urandom(8).hex()
    file_path = UPLOAD_DIR / f"{file_id}_{safe_filename}"

    try:
        # 保存上传的文件（使用流式写入控制内存）
        with open(file_path, "wb") as buffer:
            # 使用1MB缓冲区进行大文件优化
            while chunk := file.file.read(1024 * 1024):
                if buffer.tell() + len(chunk) > MAX_FILE_SIZE:
                    raise HTTPException(413, "PDF超过大小限制")
                buffer.write(chunk)

        # 处理PDF
        success, message, company_info, tables, saved_ids, download_urls = service.process_pdf(str(file_path))

        if not success:
            raise HTTPException(status_code=400, detail=message)

        # PDF处理成功后清除数据库缓存（后台任务）
        background_tasks.add_task(DatabaseService.invalidate_cache)
        # 顺带清理超过 24h 的过期临时目录（后台任务）
        background_tasks.add_task(PDFService.cleanup_temp_dirs, 24)

        return ProcessResult(
            success=True,
            message=message,
            company_info=CompanyInfo(**company_info) if company_info else None,
            tables=[TableInfo(**t) for t in tables],
            saved_ids=saved_ids,
            download_urls=download_urls
        )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"处理失败: {str(e)}")

    finally:
        # 清理上传的文件
        if file_path.exists():
            try:
                file_path.unlink()
            except OSError:
                pass


@router.post("/process", response_model=ProcessResult)
def process_pdf_file(
    background_tasks: BackgroundTasks,
    file_path: Annotated[str, Query(description="PDF文件路径")],
    service: Annotated[PDFService, Depends(get_pdf_service)]
):
    """
    处理已存在的PDF文件（服务器上的文件）

    优化：
    - 处理成功后自动清除数据库查询缓存
    - 路由为普通 def：长 CPU 任务由 FastAPI 线程池执行，不阻塞事件循环
    """
    pdf_path = (UPLOAD_DIR / file_path).resolve()
    if pdf_path.parent != UPLOAD_DIR.resolve():
        raise HTTPException(403, "仅允许处理上传目录中的文件")
    if pdf_path.is_file() and pdf_path.stat().st_size > MAX_FILE_SIZE:
        raise HTTPException(413, "PDF超过大小限制")

    if not pdf_path.exists() or not pdf_path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    if pdf_path.suffix.lower() != ".pdf":
        raise HTTPException(status_code=400, detail="只支持PDF文件")

    try:
        success, message, company_info, tables, saved_ids, download_urls = service.process_pdf(str(pdf_path))

        if not success:
            raise HTTPException(status_code=400, detail=message)

        # 处理成功后清除缓存
        background_tasks.add_task(DatabaseService.invalidate_cache)

        return ProcessResult(
            success=True,
            message=message,
            company_info=CompanyInfo(**company_info) if company_info else None,
            tables=[TableInfo(**t) for t in tables],
            saved_ids=saved_ids,
            download_urls=download_urls
        )

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"处理失败: {str(e)}")


@router.post("/cleanup")
async def cleanup_temp_files():
    """
    清理过期的临时文件

    删除超过24小时的临时目录
    """
    PDFService.cleanup_temp_dirs(max_age_hours=24)
    return {"message": "临时文件清理完成"}
