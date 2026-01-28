"""
日志文件解析模块
"""
from typing import List, Dict, Optional, Tuple
import re


class RegisterChange:
    """寄存器变化"""
    def __init__(self, register: str, old_value: str, new_value: str):
        self.register = register
        self.old_value = old_value
        self.new_value = new_value


class MemoryOperation:
    """内存操作"""
    def __init__(self, op_type: str, address: str, instruction_address: str, 
                 data_size: int, data_value: str):
        self.type = op_type  # 'read' or 'write'
        self.address = address
        self.instruction_address = instruction_address
        self.data_size = data_size
        self.data_value = data_value


class MemoryDumpLine:
    """内存转储行"""
    def __init__(self, address: str, data: List[str], is_modified: bool):
        self.address = address
        self.data = data
        self.is_modified = is_modified


class Instruction:
    """指令记录"""
    def __init__(self, address: str, offset: str, mnemonic: str, operands: str,
                 register_changes: List[RegisterChange], memory_ops: List[MemoryOperation],
                 memory_dump: List[MemoryDumpLine], line_number: int, raw_line: str):
        self.address = address
        self.offset = offset
        self.mnemonic = mnemonic
        self.operands = operands
        self.register_changes = register_changes
        self.memory_ops = memory_ops
        self.memory_dump = memory_dump
        self.line_number = line_number
        self.raw_line = raw_line


def parse_register_changes(register_str: str) -> List[RegisterChange]:
    """解析寄存器变化字符串
    格式：FP=0x0 -> 0x7c2a1f9170, LR=0x2a -> 0x7b76574884
    或：  X8=0x0, XZR=0x0, X2=0x7c2a1fac60 (没有箭头表示仅引用)
    """
    changes = []
    if not register_str:
        return changes
    
    # 匹配格式：REGISTER=oldValue -> newValue
    # 修复：在字符类中，- 需要转义或放在特殊位置
    pattern = r'(\w+)=([^\s,]+?)\s*->\s*([^\s,]+)'
    matches = re.finditer(pattern, register_str)
    
    for match in matches:
        changes.append(RegisterChange(
            register=match.group(1),
            old_value=match.group(2),
            new_value=match.group(3)
        ))
    
    # 如果没有找到任何变化，可能是仅引用格式，不记录为变化
    return changes


def parse_memory_operation(line: str) -> Optional[MemoryOperation]:
    """解析内存操作"""
    # memory write at 0x7c2a1f9178, instruction address = 0x7b7657484c, data size = 8, data value = 2a00000000000000
    write_pattern = r'memory write at (0x[0-9a-f]+), instruction address = (0x[0-9a-f]+), data size = (\d+), data value = ([0-9a-f]+)'
    write_match = re.search(write_pattern, line, re.IGNORECASE)
    if write_match:
        return MemoryOperation(
            op_type='write',
            address=write_match.group(1),
            instruction_address=write_match.group(2),
            data_size=int(write_match.group(3)),
            data_value=write_match.group(4)
        )
    
    # memory read at 0x7b7663d414, instruction address = 0x7b76531d04, data size = 4, data value = f4000000
    read_pattern = r'memory read at (0x[0-9a-f]+), instruction address = (0x[0-9a-f]+), data size = (\d+), data value = ([0-9a-f]+)'
    read_match = re.search(read_pattern, line, re.IGNORECASE)
    if read_match:
        return MemoryOperation(
            op_type='read',
            address=read_match.group(1),
            instruction_address=read_match.group(2),
            data_size=int(read_match.group(3)),
            data_value=read_match.group(4)
        )
    
    return None


def parse_memory_dump_line(line: str) -> Optional[MemoryDumpLine]:
    """解析内存转储行
    格式： 7c2a1f9178  2a 00 00 00 00 00 00 00 c0 91 1f 2a 7c 00 00 00  |*..........*|...|
    或：*7c2a1f9178  2a 00 00 00 00 00 00 00 c0 91 1f 2a 7c 00 00 00  |*..........*|...|
    """
    trimmed = line.strip()
    if not trimmed:
        return None
    
    # 检查是否是内存转储行
    if not re.match(r'^[*\s]?[0-9a-f]+\s+[0-9a-f\s]+\|', trimmed, re.IGNORECASE):
        return None
    
    is_modified = trimmed.startswith('*')
    clean_line = trimmed[1:].strip() if is_modified else trimmed
    
    parts = clean_line.split()
    if len(parts) < 2:
        return None
    
    address = parts[0]
    hex_data = []
    
    # 提取十六进制数据（直到遇到 | 符号）
    for part in parts[1:]:
        if part.startswith('|'):
            break
        if re.match(r'^[0-9a-f]{2}$', part, re.IGNORECASE):
            hex_data.append(part)
    
    return MemoryDumpLine(
        address=address,
        data=hex_data,
        is_modified=is_modified
    )


def parse_instruction_line(line: str, line_number: int) -> Optional[Instruction]:
    """解析指令行
    格式：0x7b7657484c	0x6884c	stp	x29, x30, [sp, #-16]!	;FP=0x0, LR=0x2a, SP=0x7c2a1f9180 -> 0x7c2a1f9170
    或：  0x7b76574850	0x68850		mov	x29, sp	;FP=0x0 -> 0x7c2a1f9170, SP=0x7c2a1f9170
    """
    trimmed = line.strip()
    if not trimmed or not trimmed.startswith('0x'):
        return None
    
    # 使用正则表达式分割，处理多个连续的 tab
    parts = [p for p in re.split(r'\t+', trimmed) if p]
    if len(parts) < 3:
        return None
    
    address = parts[0]
    offset = parts[1]
    
    # 合并剩余部分（处理指令和寄存器变化）
    rest = '\t'.join(parts[2:])
    
    # 分离指令和寄存器变化
    semicolon_index = rest.find(';')
    
    if semicolon_index != -1:
        instruction_str = rest[:semicolon_index].strip()
        register_str = rest[semicolon_index + 1:].strip()
    else:
        instruction_str = rest.strip()
        register_str = ''
    
    # 解析指令助记符和操作数
    instruction_parts = instruction_str.split(maxsplit=1)
    mnemonic = instruction_parts[0] if instruction_parts else ''
    operands = instruction_parts[1] if len(instruction_parts) > 1 else ''
    
    return Instruction(
        address=address,
        offset=offset,
        mnemonic=mnemonic,
        operands=operands,
        register_changes=parse_register_changes(register_str),
        memory_ops=[],
        memory_dump=[],
        line_number=line_number,
        raw_line=line
    )


def parse_log_file(file_path: str) -> Tuple[List[Instruction], Optional[str]]:
    """解析日志文件"""
    instructions = []
    initial_sp = None
    
    current_instruction: Optional[Instruction] = None
    memory_dump_lines: List[MemoryDumpLine] = []
    memory_ops: List[MemoryOperation] = []
    
    with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
        for line_num, line in enumerate(f, 1):
            trimmed = line.strip()
            
            # 检查初始栈指针
            if trimmed.startswith('Original SP:'):
                match = re.search(r'Original SP:\s*(0x[0-9a-f]+)', trimmed, re.IGNORECASE)
                if match:
                    initial_sp = match.group(1)
                continue
            
            # 检查返回值
            if trimmed.startswith('Return value'):
                continue
            
            # 检查内存操作
            memory_op = parse_memory_operation(trimmed)
            if memory_op:
                memory_ops.append(memory_op)
                continue
            
            # 检查内存转储行
            dump_line = parse_memory_dump_line(trimmed)
            if dump_line:
                memory_dump_lines.append(dump_line)
                continue
            
            # 检查指令行
            instruction = parse_instruction_line(trimmed, line_num)
            if instruction:
                # 保存之前的指令（如果有）
                if current_instruction:
                    current_instruction.memory_ops = memory_ops
                    current_instruction.memory_dump = memory_dump_lines
                    instructions.append(current_instruction)
                
                # 开始新的指令
                current_instruction = instruction
                memory_ops = []
                memory_dump_lines = []
                continue
    
    # 保存最后一个指令
    if current_instruction:
        current_instruction.memory_ops = memory_ops
        current_instruction.memory_dump = memory_dump_lines
        instructions.append(current_instruction)
    
    return instructions, initial_sp
