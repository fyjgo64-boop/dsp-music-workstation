function [4:0] glyph_row;
    input [7:0] character;
    input [2:0] row;
    reg [34:0] pixels;
    begin
        case (character)
            "0": pixels = 35'h3a33ae62e;
            "1": pixels = 35'h11842108e;
            "2": pixels = 35'h3a211111f;
            "3": pixels = 35'h78213063e;
            "4": pixels = 35'h08ca97c42;
            "5": pixels = 35'h7e1e0862e;
            "6": pixels = 35'h1910f462e;
            "7": pixels = 35'h7c2222108;
            "8": pixels = 35'h3a317462e;
            "9": pixels = 35'h3a317844c;
            "A": pixels = 35'h3a31fc631;
            "B": pixels = 35'h7a31f463e;
            "C": pixels = 35'h3a308422e;
            "D": pixels = 35'h7a318c63e;
            "E": pixels = 35'h7e10f421f;
            "F": pixels = 35'h7e10f4210;
            "G": pixels = 35'h3a30bc62e;
            "H": pixels = 35'h4631fc631;
            "I": pixels = 35'h38842108e;
            "J": pixels = 35'h1c4214a4c;
            "K": pixels = 35'h4654c5251;
            "L": pixels = 35'h42108421f;
            "M": pixels = 35'h4775ac631;
            "N": pixels = 35'h47359c631;
            "O": pixels = 35'h3a318c62e;
            "P": pixels = 35'h7a31f4210;
            "Q": pixels = 35'h3a318d64d;
            "R": pixels = 35'h7a31f5251;
            "S": pixels = 35'h3e107043e;
            "T": pixels = 35'h7c8421084;
            "U": pixels = 35'h46318c62e;
            "V": pixels = 35'h46318c544;
            "W": pixels = 35'h4631ad771;
            "X": pixels = 35'h462a22a31;
            "Y": pixels = 35'h462a21084;
            "Z": pixels = 35'h7c222221f;
            default: pixels = 0;
        endcase
        glyph_row = row < 7 ? pixels[(6 - row) * 5 +: 5] : 5'b0;
    end
endfunction
