(* Source of struct_array_index.iplc, compiled with IronPLC 0.255.0:
       ironplcc compile struct_array_index.st --output struct_array_index.iplc
   An array inside a structure: the compiler builds each index with
   LOAD_CONST_I64 / SUB_I64 / ADD_I64 (lower bound, field offset). *)
TYPE
  IMG : STRUCT
    total : DINT;
    arr   : ARRAY [1..4] OF DINT;
  END_STRUCT;
END_TYPE

PROGRAM main
  VAR
    proc_out : IMG;
    i        : INT := 3;
  END_VAR
  proc_out.arr[2] := 7;
  proc_out.arr[i] := 9;
  proc_out.total := proc_out.arr[2] + proc_out.arr[i];
END_PROGRAM
