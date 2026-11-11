import faulthandler
import os
import sys

faulthandler.enable()
print("python", sys.version, flush=True)
print("prefix", sys.prefix, flush=True)
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
os.environ["OMP_NUM_THREADS"] = "1"
print("importing", flush=True)
from ortools.sat.python import cp_model

print("imported", cp_model, flush=True)
model = cp_model.CpModel()
flag = model.new_bool_var("x")
model.maximize(flag)
solver = cp_model.CpSolver()
print("solving", flush=True)
status = solver.solve(model)
print("status", solver.status_name(status), solver.value(flag), flush=True)
