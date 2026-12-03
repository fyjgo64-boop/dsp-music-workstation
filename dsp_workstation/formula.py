from operator import add, mul, neg, sub, truediv
import re

import numpy as np


EXAMPLE = r'x(t)=A\sin(2\pi f t)+\frac{A}{3}\sin(6\pi f t)'


FUNCTIONS = {
    'sin': np.sin, 'cos': np.cos, 'tan': np.tan, 'sinh': np.sinh, 'cosh': np.cosh,
    'tanh': np.tanh, 'arcsin': np.arcsin, 'arccos': np.arccos, 'arctan': np.arctan,
    'exp': np.exp, 'ln': np.log, 'log': np.log10, 'sqrt': np.sqrt, 'abs': np.abs,
    'floor': np.floor, 'ceil': np.ceil, 'sgn': np.sign, 'sinc': np.sinc,
    'mod': np.mod, 'min': np.minimum, 'max': np.maximum, 'heaviside': lambda x: np.heaviside(x, 0.5),
}
OPERATORS = {'+': add, '-': sub, '*': mul, '/': truediv, '^': np.power,
             '<': np.less, '>': np.greater, '<=': np.less_equal, '>=': np.greater_equal, '=': np.equal}
SYMBOLS = {'t', 'n', 'f', 'A', 'pi', 'e', 'omega', 'fs'}
COMMANDS = {'cdot': '*', 'times': '*', 'div': '/', 'le': '<=', 'leq': '<=', 'ge': '>=', 'geq': '>=',
            'pi': 'pi', 'omega': 'omega', 'frac': 'frac', 'dfrac': 'frac', 'tfrac': 'frac'}
TOKEN = re.compile(r'\s+|\\[A-Za-z]+|\\[,;! ]|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|'
                   r'[A-Za-z_]+|<=|>=|[+*/^=,<>(){}\[\]-]')


def _tokens(text):
    text = text.replace('−', '-').replace('π', r'\pi ').replace('ω', r'\omega ')
    text = re.sub(r'\\left\s*\|', 'abs(', text)
    text = re.sub(r'\\right\s*\|', ')', text)
    text = re.sub(r'\\(?:left|right|bigl|bigr)\b', '', text)
    text = re.sub(r'\\(?:operatorname|mathrm)\{([A-Za-z]+)\}', r'\1', text)
    text = re.sub(r'\\(?:quad|qquad)\b', ' ', text)
    result = []
    cursor = 0
    while cursor < len(text):
        match = TOKEN.match(text, cursor)
        if not match:
            raise ValueError(f'无法识别公式中第 {cursor + 1} 个字符')
        token = match[0]
        cursor = match.end()
        if token.isspace() or token in (r'\,', r'\;', r'\!', r'\ '):
            continue
        if token.startswith('\\'):
            command = token[1:]
            if command not in COMMANDS and command not in FUNCTIONS:
                raise ValueError(f'不支持数学命令 {token}')
            token = COMMANDS.get(command, command)
        if token.isalpha() and token not in SYMBOLS | FUNCTIONS.keys() | {'frac'}:
            if all(symbol in SYMBOLS for symbol in token):
                result.extend(token)
                continue
            raise ValueError(f'未定义的量 {token}')
        result.append(token)
    if len(result) > 200:
        raise ValueError('请将公式缩短到 200 个数学符号以内')
    return result


class _Parser:
    def __init__(self, text):
        self.tokens = _tokens(text)
        self.index = 0

    def peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else ''

    def take(self):
        token = self.peek()
        self.index += 1
        return token

    def require(self, expected):
        if self.take() != expected:
            raise ValueError(f'公式缺少 {expected}')

    def parse(self, condition=False):
        expression = self.expression()
        if condition:
            terms = []
            while self.peek() in ('<', '>', '<=', '>=', '='):
                operator = self.take()
                right = self.expression()
                terms.append((OPERATORS[operator], expression, right))
                expression = right
            if not terms:
                raise ValueError('分段条件需要比较式，例如 t < 0.01')
            expression = (lambda *tests: np.logical_and.reduce(np.broadcast_arrays(*tests)), *terms)
        if self.peek():
            raise ValueError(f'公式中有未配对或多余的符号 {self.peek()}')
        return expression

    def expression(self):
        node = self.product()
        while self.peek() in ('+', '-'):
            node = OPERATORS[self.take()], node, self.product()
        return node

    def product(self):
        node = self.signed()
        while True:
            token = self.peek()
            if token in ('*', '/'):
                node = OPERATORS[self.take()], node, self.signed()
            elif token and (token in ('(', '{', '[') or token[0].isalnum() or token[0] == '.'):
                node = mul, node, self.signed()
            else:
                return node

    def signed(self):
        if self.peek() in ('+', '-'):
            operator = self.take()
            value = self.signed()
            return (neg, value) if operator == '-' else value
        node = self.atom()
        if self.peek() == '^':
            self.take()
            return np.power, node, self.signed()
        return node

    def group(self, start):
        end = {'(': ')', '{': '}', '[': ']'}[start]
        node = self.expression()
        self.require(end)
        return node

    def atom(self):
        token = self.take()
        if token in ('(', '{', '['):
            return self.group(token)
        if token == 'frac':
            self.require('{')
            numerator = self.group('{')
            self.require('{')
            return truediv, numerator, self.group('{')
        if token in FUNCTIONS:
            exponent = None
            if self.peek() == '^':
                self.take()
                exponent = self.atom()
            if token in ('mod', 'min', 'max'):
                self.require('(')
                first = self.expression()
                self.require(',')
                second = self.expression()
                self.require(')')
                node = FUNCTIONS[token], first, second
            else:
                node = FUNCTIONS[token], self.atom()
            return (np.power, node, exponent) if exponent is not None else node
        if token in SYMBOLS:
            return token
        try:
            return float(token)
        except ValueError as error:
            raise ValueError('公式中缺少数值、变量或括号内的表达式') from error


def _evaluate(node, symbols):
    if isinstance(node, tuple):
        operation, *arguments = node
        return operation(*(_evaluate(argument, symbols) for argument in arguments))
    return symbols[node] if isinstance(node, str) else np.float64(node)


class Formula:
    def __init__(self, text):
        text = text.strip()
        if not text or len(text) > 4096:
            raise ValueError('请输入 1 至 4096 个字符的数学公式')
        wrappers = ((r'\[', r'\]'), (r'\(', r'\)'), ('$$', '$$'), ('$', '$'),
                    (r'\begin{equation}', r'\end{equation}'))
        for start, end in wrappers:
            if text.startswith(start) and text.endswith(end):
                text = text[len(start):-len(end)].strip()
                break
        text = re.sub(r'^\s*[xy]\s*(?:\(\s*[tn]\s*\)|\[\s*n\s*\])\s*=', '', text)
        self.pieces = ()
        if text.startswith(r'\begin{cases}') and text.endswith(r'\end{cases}'):
            content = text[len(r'\begin{cases}'):-len(r'\end{cases}')]
            rows = [row.strip() for row in content.split(r'\\') if row.strip()]
            pieces = []
            for row in rows:
                parts = row.split('&', 1)
                if len(parts) != 2:
                    raise ValueError(r'分段公式每行使用表达式 & 条件')
                expression, condition = parts
                condition = re.sub(r'^\s*\\text\{if\s*\}', '', condition.strip())
                test = None if re.fullmatch(r'\\text\{(?:otherwise|else|其他|其它)\}', condition) else _Parser(condition).parse(True)
                pieces.append((_Parser(expression).parse(), test))
            if not pieces or any(test is None for _, test in pieces[:-1]):
                raise ValueError('分段公式的默认条件应放在最后一行')
            self.pieces = tuple(pieces)
        else:
            self.pieces = ((_Parser(text).parse(), None),)

    def sample_range(self, start, count, *, rate, frequency, amplitude):
        indices = np.arange(start, start + count, dtype=np.float64)
        return self.samples(indices / rate, rate=rate, frequency=frequency,
                            amplitude=amplitude, indices=indices)

    def period(self, count, *, rate, frequency, amplitude):
        time = np.arange(count, dtype=np.float64) / (count * frequency)
        return self.samples(time, rate=rate, frequency=frequency, amplitude=amplitude)

    def samples(self, time, *, rate, frequency, amplitude, indices=None):
        symbols = {'t': time, 'n': time * rate if indices is None else indices,
                   'fs': rate, 'A': amplitude, 'f': frequency,
                   'pi': np.pi, 'e': np.e, 'omega': 2 * np.pi * frequency}
        with np.errstate(all='ignore'):
            result = np.zeros_like(time, dtype=np.float64)
            for expression, test in reversed(self.pieces):
                values = _evaluate(expression, symbols)
                condition = True if test is None else _evaluate(test, symbols)
                result = np.where(condition, values, result)
        if not np.isfinite(result).all():
            raise ValueError('当前采样区间的公式产生了除零、无穷大或非实数结果')
        return result
