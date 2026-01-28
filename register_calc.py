"""
寄存器状态计算模块 - 使用检查点缓存优化计算
"""
import bisect
import time
from typing import Dict, Optional, Set, List, TYPE_CHECKING

from register import Register, RegisterState

if TYPE_CHECKING:
    from lazy_parser import LazyLogParser
    from cache_worker import CacheWorker


class RegisterCalculator:
    """寄存器状态计算器
    
    使用CacheWorker的检查点进行快速计算，支持：
    1. 快速查找最近检查点
    2. 增量计算到目标位置
    3. 按需追溯特定寄存器
    """
    
    def __init__(self, parser: 'LazyLogParser', cache_worker: 'CacheWorker'):
        self.parser = parser
        self.cache_worker = cache_worker
        
        # 本地小缓存（最近访问的位置）
        self._local_cache: Dict[int, RegisterState] = {}
        self._local_cache_max_size = 50
    
    def set_parser(self, parser: 'LazyLogParser'):
        """设置解析器"""
        self.parser = parser
        self._local_cache.clear()
    
    def compute_state_at(self, index: int, registers_to_show: Optional[Set[str]] = None) -> RegisterState:
        """计算指定位置的寄存器状态
        
        Args:
            index: 指令索引
            registers_to_show: 需要显示的寄存器集合（None表示所有已修改的寄存器）
        
        Returns:
            RegisterState 对象
        """
        compute_start = time.time()
        
        if index < 0 or not self.parser:
            return RegisterState()
        
        # 检查本地缓存
        if index in self._local_cache:
            return self._local_cache[index].copy()
        
        # 找到最近的检查点
        checkpoint_index = self.cache_worker.find_nearest_checkpoint(index)
        
        if checkpoint_index >= 0:
            checkpoint_state = self.cache_worker.get_checkpoint(checkpoint_index)
            if checkpoint_state:
                state = checkpoint_state.copy()
                start_index = checkpoint_index + 1
            else:
                state = RegisterState()
                start_index = 0
        else:
            state = RegisterState()
            start_index = 0
        
        # 从检查点增量计算到目标位置
        instructions_processed = 0
        for i in range(start_index, index + 1):
            instruction = self.parser.parse_instruction_at(i)
            if instruction:
                for change in instruction.register_changes:
                    if registers_to_show is None:
                        state.update(change.register, change.new_value)
                    else:
                        normalized = Register.normalize_name(change.register)
                        if normalized in registers_to_show:
                            state.update(change.register, change.new_value)
                instructions_processed += 1
        
        # 保存到本地缓存
        self._add_to_local_cache(index, state.copy())
        
        compute_time = (time.time() - compute_start) * 1000
        if compute_time > 50:
            print(f"[RegisterCalc] 计算位置 {index}, 从检查点 {checkpoint_index} 开始, "
                  f"处理 {instructions_processed} 条指令, 耗时 {compute_time:.1f}ms")
        
        return state
    
    def compute_state_for_display(self, index: int) -> tuple:
        """计算用于显示的寄存器状态（当前状态和前一个状态）
        
        Returns:
            (current_state, prev_state, changed_registers)
        """
        if index < 0 or not self.parser:
            return RegisterState(), RegisterState(), set()
        
        # 获取所有ARM64寄存器
        all_registers = self.get_all_arm64_registers()
        
        # 计算当前状态
        current_state = self.compute_state_at(index, all_registers)
        
        # 计算前一个状态
        prev_state = RegisterState()
        if index > 0:
            prev_state = self.compute_state_at(index - 1, all_registers)
        
        # 获取当前指令修改的寄存器
        changed_registers = set()
        instruction = self.parser.parse_instruction_at(index)
        if instruction:
            for change in instruction.register_changes:
                normalized = Register.normalize_name(change.register)
                changed_registers.add(normalized)
                # 记录是X还是W被修改
                if Register.is_w_register(change.register):
                    changed_registers.add('W_' + normalized)
                else:
                    changed_registers.add('X_' + normalized)
        
        return current_state, prev_state, changed_registers
    
    def trace_register_source(self, register: str, from_index: int) -> Optional[int]:
        """追踪寄存器来源（向上查找最后一次修改的位置）
        
        Args:
            register: 寄存器名
            from_index: 从哪个位置开始向上查找
        
        Returns:
            找到的指令索引，如果没找到返回None
        """
        if from_index < 0 or not self.parser:
            return None
        
        # 获取相关寄存器（W和X）
        related_registers = self.get_related_registers(register)
        
        # 向前查找
        for i in range(from_index - 1, -1, -1):
            instruction = self.parser.parse_instruction_at(i)
            if instruction:
                for change in instruction.register_changes:
                    if change.register in related_registers:
                        return i
        
        return None
    
    def _add_to_local_cache(self, index: int, state: RegisterState):
        """添加到本地缓存"""
        if len(self._local_cache) >= self._local_cache_max_size:
            # 移除最旧的缓存（简单策略：移除第一个）
            if self._local_cache:
                oldest_key = next(iter(self._local_cache))
                del self._local_cache[oldest_key]
        
        self._local_cache[index] = state
    
    def clear_local_cache(self):
        """清空本地缓存"""
        self._local_cache.clear()
    
    @staticmethod
    def get_related_registers(register: str) -> List[str]:
        """获取相关寄存器（W和X是同一寄存器）"""
        registers = [register]
        
        if register.startswith('W') and register[1:].isdigit():
            registers.append('X' + register[1:])
        elif register.startswith('X') and register[1:].isdigit():
            registers.append('W' + register[1:])
        
        return registers
    
    @staticmethod
    def get_all_arm64_registers() -> Set[str]:
        """获取所有ARM64寄存器名"""
        registers = set()
        for i in range(31):
            registers.add(f'X{i}')
        registers.add('SP')
        registers.add('FP')
        registers.add('LR')
        return registers
    
    @staticmethod
    def get_register_sort_key(register: str) -> tuple:
        """获取寄存器排序键（降序：X30...X0, 特殊寄存器在前）"""
        special_order = {
            'SP': (0, 0),
            'FP': (0, 1),
            'LR': (0, 2),
            'PC': (0, 3),
        }
        
        if register in special_order:
            return special_order[register]
        
        if register.startswith('X') and register[1:].isdigit():
            num = int(register[1:])
            return (1, -num)  # 负数实现降序
        
        if register.startswith('W') and register[1:].isdigit():
            num = int(register[1:])
            return (1, -num)
        
        if register in ['XZR', 'WZR']:
            return (2, 0)
        
        return (3, register)
