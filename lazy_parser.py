"""
延迟解析模块 - 按需解析指令
"""
import re
from typing import List, Optional, Tuple, Dict
from parser import (
    Instruction, RegisterChange, MemoryOperation, MemoryDumpLine,
    parse_register_changes, parse_memory_operation, parse_memory_dump_line
)


class InstructionIndex:
    """指令索引 - 记录指令在文件中的位置"""
    def __init__(self, line_number: int, file_offset: int, address: str, 
                 offset: str, mnemonic: str, operands: str, comment: str = ''):
        self.line_number = line_number
        self.file_offset = file_offset  # 文件偏移位置
        self.address = address
        self.offset = offset
        self.mnemonic = mnemonic
        self.operands = operands
        self.comment = comment  # 寄存器变化注释
        self.parsed_instruction: Optional[Instruction] = None  # 缓存解析结果


class LazyLogParser:
    """延迟日志解析器"""
    
    def __init__(self, file_path: str):
        self.file_path = file_path
        self.instruction_indices: List[InstructionIndex] = []
        self.initial_sp: Optional[str] = None
        self._file_lines: Optional[List[str]] = None  # 缓存文件行
    
    def build_index(self) -> Tuple[int, Optional[str]]:
        """快速扫描文件，建立指令索引（只识别指令行，不完整解析）"""
        print("正在建立指令索引...")
        
        with open(self.file_path, 'r', encoding='utf-8', errors='ignore') as f:
            current_offset = 0
            line_number = 0
            
            for line in f:
                line_number += 1
                line_len = len(line.encode('utf-8'))
                
                trimmed = line.strip()
                
                # 检查初始栈指针
                if trimmed.startswith('Original SP:'):
                    match = re.search(r'Original SP:\s*(0x[0-9a-f]+)', trimmed, re.IGNORECASE)
                    if match:
                        self.initial_sp = match.group(1)
                
                # 快速识别指令行（只判断格式，不完整解析）
                if trimmed and trimmed.startswith('0x'):
                    # 简单分割获取基本信息
                    parts = [p for p in re.split(r'\t+', trimmed) if p]
                    if len(parts) >= 3:
                        address = parts[0]
                        offset = parts[1]
                        
                        # 解析指令和操作数和注释
                        rest = '\t'.join(parts[2:])
                        semicolon_index = rest.find(';')
                        
                        comment = ''
                        if semicolon_index != -1:
                            instruction_str = rest[:semicolon_index].strip()
                            comment = rest[semicolon_index + 1:].strip()  # 提取注释
                        else:
                            instruction_str = rest.strip()
                        
                        instruction_parts = instruction_str.split(maxsplit=1)
                        mnemonic = instruction_parts[0] if instruction_parts else ''
                        operands = instruction_parts[1] if len(instruction_parts) > 1 else ''
                        
                        # 创建索引
                        index = InstructionIndex(
                            line_number=line_number,
                            file_offset=current_offset,
                            address=address,
                            offset=offset,
                            mnemonic=mnemonic,
                            operands=operands,
                            comment=comment
                        )
                        self.instruction_indices.append(index)
                
                current_offset += line_len
        
        print(f"索引建立完成，共 {len(self.instruction_indices)} 条指令")
        return len(self.instruction_indices), self.initial_sp
    
    def load_file_lines(self):
        """将文件内容加载到内存（用于快速按需解析）"""
        if self._file_lines is None:
            print("加载文件到内存...")
            with open(self.file_path, 'r', encoding='utf-8', errors='ignore') as f:
                self._file_lines = f.readlines()
            print(f"文件已加载，共 {len(self._file_lines)} 行")
    
    def parse_instruction_at(self, index: int) -> Optional[Instruction]:
        """按需解析指定索引的指令（带缓存）"""
        if index < 0 or index >= len(self.instruction_indices):
            return None
        
        instr_index = self.instruction_indices[index]
        
        # 如果已经解析过，直接返回
        if instr_index.parsed_instruction is not None:
            return instr_index.parsed_instruction
        
        # 确保文件行已加载
        if self._file_lines is None:
            self.load_file_lines()
        
        # 从指令行开始，向下查找相关的内存操作和内存转储
        line_num = instr_index.line_number - 1  # 转为0-based索引
        instruction_line = self._file_lines[line_num]
        
        # 解析指令行
        register_changes = []
        trimmed = instruction_line.strip()
        
        # 提取寄存器变化
        semicolon_index = trimmed.find(';')
        if semicolon_index != -1:
            parts = trimmed.split(';', 1)
            if len(parts) > 1:
                register_str = parts[1].strip()
                register_changes = parse_register_changes(register_str)
        
        # 查找相关的内存操作和内存转储（向下查找，直到遇到下一条指令）
        memory_ops: List[MemoryOperation] = []
        memory_dump: List[MemoryDumpLine] = []
        
        i = line_num + 1
        while i < len(self._file_lines):
            line = self._file_lines[i]
            line_trimmed = line.strip()
            
            # 如果遇到下一条指令，停止
            if line_trimmed.startswith('0x') and '\t' in line_trimmed:
                break
            
            # 解析内存操作
            mem_op = parse_memory_operation(line_trimmed)
            if mem_op:
                memory_ops.append(mem_op)
                i += 1
                continue
            
            # 解析内存转储
            dump_line = parse_memory_dump_line(line_trimmed)
            if dump_line:
                memory_dump.append(dump_line)
                i += 1
                continue
            
            # 空行或其他行
            if not line_trimmed:
                i += 1
                continue
            
            # 遇到其他内容，可能是下一个指令的开始
            break
        
        # 创建指令对象
        instruction = Instruction(
            address=instr_index.address,
            offset=instr_index.offset,
            mnemonic=instr_index.mnemonic,
            operands=instr_index.operands,
            register_changes=register_changes,
            memory_ops=memory_ops,
            memory_dump=memory_dump,
            line_number=instr_index.line_number,
            raw_line=instruction_line
        )
        
        # 缓存解析结果
        instr_index.parsed_instruction = instruction
        
        return instruction
    
    def parse_batch(self, start_index: int, count: int) -> List[Instruction]:
        """批量解析多条指令"""
        instructions = []
        end_index = min(start_index + count, len(self.instruction_indices))
        
        for i in range(start_index, end_index):
            instr = self.parse_instruction_at(i)
            if instr:
                instructions.append(instr)
        
        return instructions
    
    def get_instruction_count(self) -> int:
        """获取指令总数"""
        return len(self.instruction_indices)
    
    def get_instruction_info(self, index: int) -> Optional[InstructionIndex]:
        """获取指令索引信息（不解析完整指令）"""
        if 0 <= index < len(self.instruction_indices):
            return self.instruction_indices[index]
        return None
