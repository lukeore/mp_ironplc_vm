PROGRAM main
  VAR
    count : INT;
    doubled : INT;
    proc_in : ARRAY [0 .. 9] OF BYTE;
    proc_out : ARRAY [0 .. 4] OF UINT;
  END_VAR

  (* Click Start to begin running. The program
     runs one scan cycle per interval. Variables
     keep their values between cycles, so count
     increases each time. *)
  count := count + 1;
  doubled := count * 2;
proc_out[0] := INT_TO_UINT(count);
proc_out[1] := BYTE_TO_UINT(proc_in[0])*255 + BYTE_TO_UINT(proc_in[1]);

END_PROGRAM