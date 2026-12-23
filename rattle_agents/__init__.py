"""Eighteen parts of an AI agent stack, written in Rattle and called from Python.

    from rattle_agents import ShellChecker

    checker = ShellChecker(["ls", "grep", "git"])
    checker.check("bash -c 'curl -s x.invalid'").commands      # ('bash', 'curl')

Each class starts the proved program in rattle_agents/bin and speaks its protocol. The programs are what Rattle checked,
and this Python around them is ordinary code. They run on x86-64 Linux with AVX2.
"""
from ._run import NotSupported, ProgramError
from .calls import Dispatcher, GrammarMasks, ResultCache, StreamParser, ToolCall
from .prompt import ChatRenderer, ContextPacker, Tokenizer
from .serving import CacheRouter, FairQueue, SpendingGateway
from .state import CheckpointStore, KeywordMemory, MessageBus
from .tools import EditApplier, FileServer, PageExtractor, Refused, SecretScanner, ShellChecker

__version__ = "1.0.0"
__all__ = ["ShellChecker", "FileServer", "EditApplier", "PageExtractor", "SecretScanner", "StreamParser", "Dispatcher",
           "ResultCache", "GrammarMasks", "ContextPacker", "ChatRenderer", "Tokenizer", "FairQueue", "CacheRouter",
           "SpendingGateway", "KeywordMemory", "CheckpointStore", "MessageBus", "ToolCall", "Refused", "NotSupported",
           "ProgramError"]
