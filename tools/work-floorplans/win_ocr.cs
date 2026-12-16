// Local Windows OCR adapter. One PNG on stdin, one UTF-8 JSON word array
// on stdout. Coordinates refer to the supplied image (right/bottom exclusive).
// Requires Windows 10/11, a user OCR language pack and the Windows SDK.
// Build from the repository root using PowerShell. Keep binaries out of Git.
/*
$gac = "$env:WINDIR\Microsoft.NET\assembly\GAC_MSIL"
$libs = 'System.Runtime','System.Runtime.WindowsRuntime','System.Collections','System.Threading.Tasks','System.Runtime.InteropServices.WindowsRuntime'
$refs = foreach ($name in $libs) {
    '/r:' + (Get-Item "$gac\$name\*\$name.dll" | Select-Object -First 1).FullName
}
$metadata = (Get-Item "${env:ProgramFiles(x86)}\Windows Kits\10\UnionMetadata\10.*\Windows.winmd" | Sort-Object FullName -Descending | Select-Object -First 1).FullName
$bin = "$env:LOCALAPPDATA\Jippin\WorkOCR"
New-Item -ItemType Directory -Path $bin -Force | Out-Null
& "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe "/out:$bin\win_ocr.exe" /reference:System.Web.Extensions.dll "/reference:$metadata" @refs tools\work-floorplans\win_ocr.cs
*/
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;
using Windows.Graphics.Imaging;
using Windows.Media.Ocr;

internal static class WindowsOcr
{
    private static string ReadWords(MemoryStream input)
    {
        if (input.Length < 8 || BitConverter.ToString(input.GetBuffer(), 0, 8) != "89-50-4E-47-0D-0A-1A-0A")
            throw new InvalidDataException();

        var engine = OcrEngine.TryCreateFromUserProfileLanguages();
        if (engine == null)
            throw new InvalidOperationException();

        input.Position = 0;
        using (var stream = input.AsRandomAccessStream())
        {
            var decoder = BitmapDecoder.CreateAsync(stream).AsTask().GetAwaiter().GetResult();
            if (decoder.PixelWidth > OcrEngine.MaxImageDimension ||
                decoder.PixelHeight > OcrEngine.MaxImageDimension ||
                (long)decoder.PixelWidth * decoder.PixelHeight > 24000000)
                throw new InvalidDataException();

            using (var bitmap = decoder.GetSoftwareBitmapAsync().AsTask().GetAwaiter().GetResult())
            {
                var result = engine.RecognizeAsync(bitmap).AsTask().GetAwaiter().GetResult();
                var words = new List<object>();
                foreach (var line in result.Lines)
                {
                    foreach (var word in line.Words)
                    {
                        var r = word.BoundingRect;
                        words.Add(new {
                            text = word.Text,
                            box = new int[] {
                                (int)Math.Floor(r.X), (int)Math.Floor(r.Y),
                                (int)Math.Ceiling(r.X + r.Width), (int)Math.Ceiling(r.Y + r.Height)
                            }
                        });
                    }
                }
                return new JavaScriptSerializer().Serialize(words);
            }
        }
    }

    [MTAThread]
    public static int Main()
    {
        try
        {
            using (var source = Console.OpenStandardInput())
            using (var input = new MemoryStream())
            {
                var buffer = new byte[65536];
                int count;
                while ((count = source.Read(buffer, 0, buffer.Length)) > 0)
                {
                    if (input.Length + count > 100 * 1024 * 1024)
                        throw new InvalidDataException();
                    input.Write(buffer, 0, count);
                }
                byte[] bytes = Encoding.UTF8.GetBytes(ReadWords(input));
                Console.OpenStandardOutput().Write(bytes, 0, bytes.Length);
            }
            return 0;
        }
        catch (Exception)
        {
            // Never log image bytes, extracted text or private paths.
            Console.Error.WriteLine("Windows OCR unavailable or invalid input.");
            return 1;
        }
    }
}
