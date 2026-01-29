"""
寄存器数据流分析追踪系统 - 主程序（重构版）

使用模块化架构：
- cache_worker.py: 后台预缓存线程
- register_calc.py: 寄存器状态计算
- instruction_view.py: 虚拟滚动指令视图
- ui_components.py: UI组件工厂
"""
import sys
import time
from pathlib import Path
from typing import Optional, List

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QSplitter, QFileDialog, QMessageBox, QMenu, QTableWidgetItem,
    QAbstractItemView, QFrame, QLabel
)
from PySide6.QtCore import Qt, Signal, QThread, QTimer
from PySide6.QtGui import QColor, QKeySequence, QShortcut

from parser import Instruction
from lazy_parser import LazyLogParser
from register import Register, RegisterState
from cache_worker import CacheWorker
from register_calc import RegisterCalculator
from instruction_view import VirtualScrollTable, InstructionViewController
from ui_components import UIFactory, get_dark_stylesheet


class ParseThread(QThread):
    """文件解析线程"""
    finished = Signal(object, object)  # parser, initial_sp
    error = Signal(str)
    file_loaded = Signal()  # 文件行加载完成
    
    def __init__(self, file_path: str):
        super().__init__()
        self.file_path = file_path
    
    def run(self):
        try:
            parser = LazyLogParser(self.file_path)
            count, initial_sp = parser.build_index()
            # 在后台线程加载文件行，避免阻塞UI
            parser.load_file_lines()
            self.file_loaded.emit()
            self.finished.emit(parser, initial_sp)
        except Exception as e:
            self.error.emit(str(e))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        
        # 核心组件
        self.parser: Optional[LazyLogParser] = None
        self.instruction_count = 0
        self.initial_sp: Optional[str] = None
        
        # 后台缓存
        self.cache_worker: Optional[CacheWorker] = None
        self.register_calc: Optional[RegisterCalculator] = None
        
        # 线程
        self.parse_thread: Optional[ParseThread] = None
        
        # 指令视图控制器
        self.instruction_view: Optional[InstructionViewController] = None
        
        # 历史导航
        self.history: List[int] = []
        self.history_index = -1
        self.max_history = 100
        
        # 当前选中的寄存器
        self.selected_register: Optional[str] = None
        self.selected_index = -1
        
        # UI组件引用
        self.search_input = None
        self.status_label = None
        self.stats_label = None
        self.progress_bar = None
        self.virtual_table: Optional[VirtualScrollTable] = None  # 虚拟滚动表格
        self.register_table = None
        self.memory_display = None
        
        self.init_ui()
    
    def init_ui(self):
        self.setWindowTitle('TraceAnalyzer')
        self.setGeometry(100, 100, 1800, 1000)
        
        # 中央部件
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        
        # 主布局
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        
        # 工具栏
        toolbar, self.search_input, self.status_label, self.stats_label = UIFactory.create_toolbar({
            'load_file': self.load_file,
            'search': self.search_instruction
        })
        main_layout.addWidget(toolbar)
        
        # 进度条
        self.progress_bar = UIFactory.create_progress_bar()
        main_layout.addWidget(self.progress_bar)
        
        # 主内容区
        content_splitter = QSplitter(Qt.Horizontal)
        
        # 左侧：指令面板（使用虚拟滚动表格）
        instruction_panel = self._create_instruction_panel()
        content_splitter.addWidget(instruction_panel)
        
        # 右侧：调试面板
        debug_panel, self.register_table, self.memory_display = UIFactory.create_debug_panel()
        content_splitter.addWidget(debug_panel)
        
        # 设置分割比例
        content_splitter.setStretchFactor(0, 6)
        content_splitter.setStretchFactor(1, 4)
        
        main_layout.addWidget(content_splitter)
        
        # 初始化指令视图控制器
        self.instruction_view = InstructionViewController(None, self)
        self.instruction_view.set_virtual_table(self.virtual_table)
        self.instruction_view.scroll_stopped.connect(self.on_scroll_stopped)
        self.instruction_view.request_precache.connect(self.on_request_precache)
        
        # 虚拟表格信号连接
        self.virtual_table.selection_changed.connect(self.on_instruction_selected_virtual)
        self.virtual_table.row_clicked.connect(self.on_instruction_clicked_virtual)
        
        # 寄存器表格事件
        self.register_table.customContextMenuRequested.connect(self.show_register_menu)
        self.register_table.cellDoubleClicked.connect(self.on_register_double_click)
        self.register_table.itemSelectionChanged.connect(self.on_register_click)
        
        # 设置键盘快捷键
        self.setup_shortcuts()
    
    def _create_instruction_panel(self) -> QFrame:
        """创建指令面板（使用虚拟滚动表格）"""
        panel = QFrame()
        panel.setFrameShape(QFrame.StyledPanel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        
        # 标题
        header = QLabel('  指令执行序列')
        header.setStyleSheet("background: #2d2d30; color: #cccccc; padding: 8px; font-weight: bold;")
        layout.addWidget(header)
        
        # 虚拟滚动表格
        self.virtual_table = VirtualScrollTable()
        layout.addWidget(self.virtual_table)
        
        return panel
    
    def load_file(self):
        """加载日志文件"""
        file_path, _ = QFileDialog.getOpenFileName(
            self, '选择日志文件', '', 'Text Files (*.txt);;All Files (*)'
        )
        
        if not file_path:
            return
        
        # 清空现有数据
        self._cleanup()
        
        # 显示进度条
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)
        self.status_label.setText(f'正在建立索引: {Path(file_path).name}...')
        self.setEnabled(False)
        
        # 在后台线程中解析文件
        self.parse_thread = ParseThread(file_path)
        self.parse_thread.finished.connect(self.on_parse_finished)
        self.parse_thread.error.connect(self.on_parse_error)
        self.parse_thread.file_loaded.connect(self.on_file_lines_loaded)
        self.parse_thread.start()
    
    def _cleanup(self):
        """清理现有数据"""
        # 停止后台线程
        if self.cache_worker:
            self.cache_worker.stop()
            self.cache_worker = None
        
        self.parser = None
        self.instruction_count = 0
        self.selected_index = -1
        self.history.clear()
        self.history_index = -1
        
        if self.register_table:
            self.register_table.setRowCount(0)
        if self.memory_display:
            self.memory_display.clear()
        
        if self.instruction_view:
            self.instruction_view.clear()
    
    def on_parse_finished(self, parser: LazyLogParser, initial_sp: Optional[str]):
        """解析完成（文件行已在后台线程加载完成）"""
        self.parser = parser
        self.instruction_count = parser.get_instruction_count()
        self.initial_sp = initial_sp
        
        # 初始化后台缓存
        self.cache_worker = CacheWorker(parser, checkpoint_interval=500)
        self.cache_worker.checkpoint_ready.connect(self.on_checkpoint_ready)
        self.cache_worker.progress.connect(self.on_cache_progress)
        self.cache_worker.all_checkpoints_ready.connect(self.on_all_checkpoints_ready)
        
        # 初始化寄存器计算器
        self.register_calc = RegisterCalculator(parser, self.cache_worker)
        
        # 设置指令视图
        self.instruction_view.set_parser(parser, self.instruction_count)
        
        # 更新统计信息
        self.stats_label.setText(f'共 {self.instruction_count:,} 条指令')
        
        # 注意：文件行加载在 ParseThread 后台线程进行
        # 加载完成后会触发 on_file_lines_loaded -> delayed_update_table
        # 这里不需要立即初始化表格，等待文件行加载完成
        # 进度条和窗口启用会在 delayed_update_table 中处理
    
    def on_parse_error(self, error_msg: str):
        """解析错误"""
        QMessageBox.critical(self, '错误', f'解析文件失败：{error_msg}')
        self.setEnabled(True)
        self.progress_bar.setVisible(False)
        self.status_label.setText('加载失败')
    
    def on_file_lines_loaded(self):
        """文件行加载完成（在后台线程完成）"""
        # 文件行已在后台线程加载完成，现在可以初始化表格
        QTimer.singleShot(10, self.delayed_update_table)
    
    def delayed_update_table(self):
        """延迟更新表格（文件行已在后台线程加载完成）"""
        # 文件行已在 ParseThread 中加载，这里不再需要调用 load_file_lines()
        
        # 初始化表格
        self.instruction_view.initialize_table(500)
        
        self.status_label.setText('就绪')
        
        # 隐藏进度条并启用窗口（文件行已加载完成）
        self.progress_bar.setVisible(False)
        self.setEnabled(True)
        
        # 启动后台检查点构建
        self.cache_worker.start_building_checkpoints()
        
        # 显示加载完成消息
        # QMessageBox.information(self, '加载完成', 
        #     f'成功加载 {self.instruction_count:,} 条指令\n'
        #     f'初始SP: {self.initial_sp if self.initial_sp else "未知"}\n\n'
        #     f'后台正在构建缓存检查点...')
    
    def on_checkpoint_ready(self, index: int, state: RegisterState):
        """检查点就绪回调"""
        pass  # 可以用于更新UI提示
    
    def on_cache_progress(self, current: int, total: int):
        """缓存进度更新"""
        if total > 0:
            percent = current * 100 // total
            self.stats_label.setText(f'共 {self.instruction_count:,} 条指令 | 缓存: {percent}%')
    
    def on_all_checkpoints_ready(self):
        """所有检查点构建完成"""
        self.stats_label.setText(f'共 {self.instruction_count:,} 条指令 | 缓存完成')
        print("[缓存] 所有检查点构建完成")
    
    def on_request_precache(self, start: int, end: int):
        """响应预缓存请求"""
        if self.cache_worker:
            self.cache_worker.request_range_cache(start, end)
    
    def on_scroll_stopped(self, index: int):
        """滚动停止，更新详细信息"""
        self.selected_index = index
        self.update_selected_instruction_details()
    
    def on_instruction_clicked_virtual(self, logical_row: int):
        """虚拟表格行点击"""
        self.selected_index = logical_row
        if self.instruction_view:
            self.instruction_view.on_instruction_clicked()
        self.update_selected_instruction_details()
    
    def on_instruction_selected_virtual(self, logical_row: int):
        """虚拟表格选中变化"""
        if not self.instruction_view or not self.instruction_view.allow_heavy_update:
            return
        
        self.selected_index = logical_row
        self.update_selected_instruction_details()
    
    def update_selected_instruction_details(self):
        """更新选中指令的详细信息"""
        if self.selected_index < 0 or not self.parser:
            return
        
        detail_start = time.time()
        
        # 解析指令
        instruction = self.parser.parse_instruction_at(self.selected_index)
        if not instruction:
            return
        
        # 更新状态栏
        self.status_label.setText(f'第 {self.selected_index + 1} 条指令: {instruction.address}')
        
        # 更新寄存器显示（异步方式）
        reg_start = time.time()
        self.update_register_display(self.selected_index)
        reg_time = (time.time() - reg_start) * 1000
        
        # 更新内存显示
        mem_start = time.time()
        self.update_memory_display(instruction)
        mem_time = (time.time() - mem_start) * 1000
        
        total_time = (time.time() - detail_start) * 1000
        if total_time > 100:
            print(f"[性能] 详细信息更新: 总计{total_time:.1f}ms (寄存器:{reg_time:.1f}ms, 内存:{mem_time:.1f}ms)")
    
    def update_register_display(self, index: int):
        """更新寄存器显示"""
        if index < 0 or not self.register_calc:
            self.register_table.setRowCount(0)
            return
        
        # 获取当前指令
        instruction = self.parser.parse_instruction_at(index)
        if not instruction:
            return
        
        # 获取当前修改的寄存器
        changed_registers = set()
        for change in instruction.register_changes:
            normalized = Register.normalize_name(change.register)
            changed_registers.add(normalized)
            if Register.is_w_register(change.register):
                changed_registers.add('W_' + normalized)
            else:
                changed_registers.add('X_' + normalized)
        
        # 获取所有寄存器
        all_registers = RegisterCalculator.get_all_arm64_registers()
        
        # 计算当前和前一个状态
        current_state = self.register_calc.compute_state_at(index, all_registers)
        prev_state = RegisterState()
        if index > 0:
            prev_state = self.register_calc.compute_state_at(index - 1, all_registers)
        
        # 排序寄存器
        sorted_registers = sorted(all_registers, key=RegisterCalculator.get_register_sort_key)
        
        # 禁用更新以避免闪烁
        self.register_table.setUpdatesEnabled(False)
        try:
            self.register_table.setRowCount(len(sorted_registers))
            
            for row, register in enumerate(sorted_registers):
                is_x_series = Register.is_x_register(register)
                
                current_reg = current_state.get_register(register)
                prev_reg = prev_state.get_register(register)
                
                x_value = current_reg.get_x_value()
                w_value = current_reg.get_w_value() if is_x_series else ''
                
                x_prev = prev_reg.get_x_value()
                w_prev = prev_reg.get_w_value() if is_x_series else ''
                
                x_changed = register in changed_registers and f'X_{register}' in changed_registers
                w_changed = register in changed_registers and f'W_{register}' in changed_registers
                
                # 寄存器名
                reg_item = QTableWidgetItem(register)
                reg_item.setForeground(QColor(86, 156, 214))
                self.register_table.setItem(row, 0, reg_item)
                
                # X值
                x_item = QTableWidgetItem(x_value)
                if x_changed:
                    x_item.setBackground(QColor(37, 99, 235))
                    x_item.setForeground(QColor(255, 255, 255))
                elif x_value != x_prev:
                    x_item.setForeground(QColor(255, 198, 109))
                else:
                    x_item.setForeground(QColor(206, 145, 120))
                self.register_table.setItem(row, 1, x_item)
                
                # W值
                if is_x_series:
                    w_item = QTableWidgetItem(w_value)
                    if w_changed:
                        w_item.setBackground(QColor(37, 99, 235))
                        w_item.setForeground(QColor(255, 255, 255))
                    elif w_value != w_prev:
                        w_item.setForeground(QColor(255, 198, 109))
                    else:
                        w_item.setForeground(QColor(206, 145, 120))
                    self.register_table.setItem(row, 2, w_item)
                else:
                    empty_item = QTableWidgetItem('')
                    empty_item.setForeground(QColor(128, 128, 128))
                    self.register_table.setItem(row, 2, empty_item)
        finally:
            self.register_table.setUpdatesEnabled(True)
    
    def update_memory_display(self, instruction: Instruction):
        """更新内存显示"""
        if not instruction.memory_dump:
            self.memory_display.setPlainText('该指令没有内存转储数据')
            return
        
        lines = []
        for dump_line in instruction.memory_dump:
            address = dump_line.address
            hex_data = ' '.join(dump_line.data)
            
            ascii_str = ''.join(
                chr(int(byte, 16)) if 32 <= int(byte, 16) <= 126 else '.'
                for byte in dump_line.data
            )
            
            marker = '►' if dump_line.is_modified else ' '
            lines.append(f"{marker} {address}  {hex_data:<48} |{ascii_str}|")
        
        self.memory_display.setPlainText('\n'.join(lines))
    
    def on_register_double_click(self, row: int, column: int):
        """双击寄存器"""
        item = self.register_table.item(row, 0)
        if item:
            register = item.text()
            self.selected_register = register
            self.trace_register_source(register)
    
    def on_register_click(self):
        """单击寄存器"""
        selected_items = self.register_table.selectedItems()
        if selected_items:
            row = selected_items[0].row()
            register_item = self.register_table.item(row, 0)
            if register_item:
                self.selected_register = register_item.text()
                self.status_label.setText(f'选中寄存器: {self.selected_register} (按 PgUp 追踪来源)')
    
    def show_register_menu(self, position):
        """显示寄存器右键菜单"""
        item = self.register_table.itemAt(position)
        if not item:
            return
        
        row = item.row()
        register_item = self.register_table.item(row, 0)
        if not register_item:
            return
        
        register = register_item.text()
        menu = QMenu(self)
        trace_action = menu.addAction(f'🔍 追踪 {register} 的来源')
        
        action = menu.exec(self.register_table.mapToGlobal(position))
        if action == trace_action:
            self.trace_register_source(register)
    
    def trace_register_source(self, register: str):
        """追踪寄存器来源"""
        if self.selected_index < 0 or not self.register_calc:
            self.status_label.setText('请先选择一条指令')
            return
        
        source_index = self.register_calc.trace_register_source(register, self.selected_index)
        
        if source_index is not None:
            self.jump_to_instruction(source_index, add_history=True)
            
            QTimer.singleShot(100, lambda: self.select_register_in_table(register))
            
            source_instr = self.parser.parse_instruction_at(source_index)
            if source_instr:
                self.status_label.setText(
                    f'追踪: {register} 在第 {source_index + 1} 条指令被修改 ({source_instr.address}) (PgUp继续/PgDn返回)'
                )
        else:
            self.status_label.setText(f'未找到寄存器 {register} 的来源（可能是初始值或函数参数）')
    
    def select_register_in_table(self, register: str):
        """在寄存器表格中选中指定寄存器"""
        for row in range(self.register_table.rowCount()):
            item = self.register_table.item(row, 0)
            if item and item.text() == register:
                self.register_table.selectRow(row)
                self.register_table.scrollToItem(item)
                self.selected_register = register
                break
    
    def search_instruction(self):
        """搜索指令"""
        search_text = self.search_input.text().strip()
        if not search_text or not self.parser:
            return
        
        found_index = -1
        
        # 纯数字当作行号
        if search_text.isdigit():
            line_num = int(search_text)
            if 1 <= line_num <= self.instruction_count:
                found_index = line_num - 1
            else:
                QMessageBox.information(self, '搜索结果', 
                    f'行号超出范围（1-{self.instruction_count}）')
                return
        else:
            # 搜索地址或偏移
            search_lower = search_text.lower()
            start_index = self.selected_index + 1 if self.selected_index >= 0 else 0
            
            for i in range(start_index, self.instruction_count):
                instr_info = self.parser.get_instruction_info(i)
                if instr_info and (search_lower in instr_info.address.lower() or
                    search_lower in instr_info.offset.lower()):
                    found_index = i
                    break
            
            if found_index == -1:
                for i in range(0, start_index):
                    instr_info = self.parser.get_instruction_info(i)
                    if instr_info and (search_lower in instr_info.address.lower() or
                        search_lower in instr_info.offset.lower()):
                        found_index = i
                        break
        
        if found_index != -1:
            self.jump_to_instruction(found_index, add_history=True)
            self.status_label.setText(f'找到匹配项: 第 {found_index + 1} 条指令')
        else:
            QMessageBox.information(self, '搜索结果', f'未找到匹配 "{search_text}" 的指令')
    
    def setup_shortcuts(self):
        """设置键盘快捷键"""
        QShortcut(QKeySequence('Ctrl+F'), self).activated.connect(
            lambda: self.search_input.setFocus())
        QShortcut(QKeySequence('F3'), self).activated.connect(self.search_instruction)
        QShortcut(QKeySequence('Ctrl+O'), self).activated.connect(self.load_file)
        QShortcut(QKeySequence('Up'), self).activated.connect(lambda: self.navigate_instruction(-1))
        QShortcut(QKeySequence('Down'), self).activated.connect(lambda: self.navigate_instruction(1))
        QShortcut(QKeySequence('PgUp'), self).activated.connect(self.quick_trace_register)
        QShortcut(QKeySequence('PgDown'), self).activated.connect(self.navigate_history_back)
    
    def navigate_instruction(self, delta: int):
        """键盘导航指令"""
        if not self.parser or not self.virtual_table:
            return
        
        if self.instruction_view:
            self.instruction_view.allow_heavy_update = True
            self.instruction_view.is_scrolling = False
        
        current = self.virtual_table.get_selected_logical_row()
        if current < 0:
            new_row = 0
        else:
            new_row = max(0, min(self.instruction_count - 1, current + delta))
        
        if new_row != current:
            self.virtual_table.select_logical_row(new_row)
            self.selected_index = new_row
            self.update_selected_instruction_details()
    
    def add_to_history(self, index: int):
        """添加到历史记录"""
        if self.history and self.history_index < len(self.history) - 1:
            self.history = self.history[:self.history_index + 1]
        
        if not self.history or self.history[-1] != index:
            self.history.append(index)
            if len(self.history) > self.max_history:
                self.history.pop(0)
            else:
                self.history_index = len(self.history) - 1
        else:
            self.history_index = len(self.history) - 1
    
    def quick_trace_register(self):
        """PgUp: 快速追踪寄存器来源"""
        if not self.parser:
            return
        
        if self.selected_register:
            self.trace_register_source(self.selected_register)
        else:
            self.status_label.setText('提示: 请先选中一个寄存器，然后按 PgUp 追踪来源')
    
    def navigate_history_back(self):
        """PgDn: 返回历史位置"""
        if not self.parser or not self.history:
            self.status_label.setText('没有历史记录')
            return
        
        if self.history_index > 0:
            self.history_index -= 1
            target_index = self.history[self.history_index]
            self.jump_to_instruction(target_index, add_history=False)
            
            if self.selected_register:
                QTimer.singleShot(100, lambda: self.select_register_in_table(self.selected_register))
            
            self.status_label.setText(f'后退到第 {target_index + 1} 行 ({self.history_index + 1}/{len(self.history)})')
        else:
            self.status_label.setText('已经是最早的历史记录')
    
    def jump_to_instruction(self, index: int, add_history: bool = True):
        """跳转到指定指令"""
        if index < 0 or index >= self.instruction_count or not self.virtual_table:
            return
        
        if add_history:
            if self.selected_index >= 0:
                if not self.history:
                    self.add_to_history(self.selected_index)
                elif self.history_index >= 0 and self.history[self.history_index] != self.selected_index:
                    self.add_to_history(self.selected_index)
            self.add_to_history(index)
        
        if self.instruction_view:
            self.instruction_view.allow_heavy_update = True
            self.instruction_view.is_scrolling = False
        
        self.virtual_table.select_logical_row(index)
        self.selected_index = index
        self.update_selected_instruction_details()
    
    def closeEvent(self, event):
        """窗口关闭事件"""
        if self.cache_worker:
            self.cache_worker.stop()
        if self.virtual_table:
            self.virtual_table.clear()
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    app.setStyleSheet(get_dark_stylesheet())
    
    window = MainWindow()
    window.show()
    
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
